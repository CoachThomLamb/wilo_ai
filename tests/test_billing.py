"""Paid plans (#248, wilo/billing.py): the free week, the weekly coaching allowance, Stripe Checkout, the Customer
Portal and the webhook, over HTTP in-process on a throwaway Postgres (tests/pg_testdb.py). Stripe itself is never
called: the three calls out are stubbed, and webhook events are signed here with a test secret, the way Stripe signs
them. Every name and id here is made up."""

import hashlib
import hmac
import json
import os
import time
import unittest
from datetime import datetime, timedelta, timezone

import firebase_admin.auth

from test_chat import FakeClaude, message, text
from test_tracker_pg import ServerTestCase
from test_wilo_data import OTHER, UID
from wilo import billing, chat

SECRET = 'whsec_test_only'
STRIPE_ENV = {'STRIPE_SECRET_KEY': 'sk_test_fake', 'STRIPE_PRICE_SOLO': 'price_solo_test',
              'STRIPE_WEBHOOK_SECRET': SECRET}
NOW = datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc)  # a Wednesday


def sign(payload, secret=SECRET, at=None):
    """A Stripe-Signature header for payload, as Stripe makes it."""
    at = at or int(time.time())
    mac = hmac.new(secret.encode(), f'{at}.{payload}'.encode(), hashlib.sha256).hexdigest()
    return f't={at},v1={mac}'


class PureTest(unittest.TestCase):
    def test_week_starts_monday_midnight_local(self):
        start = billing.week_start(NOW)
        self.assertEqual((start.weekday(), start.hour, start.minute), (0, 0, 0))
        self.assertEqual(start.date().isoformat(), '2026-12-07')
        self.assertEqual(billing.week_start(start), start)
        self.assertEqual(billing.week_start(start - timedelta(seconds=1)), start - timedelta(days=7))

    def test_checkout_params(self):
        saved = os.environ.copy()
        os.environ.update(STRIPE_ENV)
        try:
            p = billing.checkout_params(None, 'u1', 'a@example.com', 'https://hiwilo.com')
            self.assertEqual(p['mode'], 'subscription')
            self.assertEqual(p['line_items'], [{'price': 'price_solo_test', 'quantity': 1}])
            self.assertEqual((p['client_reference_id'], p['subscription_data']['metadata']), ('u1', {'uid': 'u1'}))
            self.assertEqual(p['customer_email'], 'a@example.com')
            self.assertEqual(p['success_url'], 'https://hiwilo.com/?billing=success')
            self.assertNotIn('trial_period_days', p['subscription_data'])  # no card up front by default
            known = {'stripe_customer_id': 'cus_1', 'stripe_subscription_id': None, 'status': None}
            p = billing.checkout_params(known, 'u1', 'a@example.com', 'https://hiwilo.com')
            self.assertEqual(p['customer'], 'cus_1')  # the customer we know, not a new one
            self.assertNotIn('customer_email', p)
            os.environ['WILO_TRIAL_REQUIRES_CARD'] = '1'
            self.assertEqual(billing.checkout_params(None, 'u1', None, 'x')['subscription_data']['trial_period_days'], 7)
            had = {'stripe_customer_id': 'cus_1', 'stripe_subscription_id': 'sub_old', 'status': 'canceled'}
            self.assertNotIn('trial_period_days', billing.checkout_params(had, 'u1', None, 'x')['subscription_data'])
        finally:
            os.environ.clear()
            os.environ.update(saved)

    def test_period_end_old_and_new_api_shapes(self):
        ts = int(NOW.timestamp())
        self.assertEqual(billing.period_end({'current_period_end': ts}), NOW)
        self.assertEqual(billing.period_end({'items': {'data': [{'current_period_end': ts}]}}), NOW)
        self.assertIsNone(billing.period_end({}))


class BillingTestCase(ServerTestCase):
    """The server with Stripe test keys set (billing on) and Stripe's calls stubbed."""

    def setUp(self):
        super().setUp()
        self.env = os.environ.copy()
        os.environ.update(STRIPE_ENV)
        self.calls = {'checkout': [], 'portal': []}
        self.subs = {}
        self.saved_stripe = (billing.create_checkout, billing.create_portal, billing.get_subscription,
                             chat.uncapped_uids, dict(billing.ALLOWANCE))
        billing.create_checkout = lambda p: self.calls['checkout'].append(p) or {'url': 'https://checkout.test/s'}
        billing.create_portal = lambda p: self.calls['portal'].append(p) or {'url': 'https://portal.test/s'}
        billing.get_subscription = lambda sub_id: self.subs[sub_id]
        chat.uncapped_uids = lambda: set()
        firebase_admin.auth.verify_id_token = lambda tok: {'uid': {'my-token': UID, 'other-token': OTHER}[tok],
                                                           'email': 'someone@example.com'}

    def tearDown(self):
        (billing.create_checkout, billing.create_portal, billing.get_subscription, chat.uncapped_uids,
         allowance) = self.saved_stripe
        billing.ALLOWANCE.update(allowance)
        os.environ.clear()
        os.environ.update(self.env)
        super().tearDown()

    def status(self, token='my-token'):
        r = self.http.get('/billing/status', headers=self.h(token))
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def chat(self, msg='hi'):
        return self.http.post('/chat', json={'message': msg}, headers=self.h())

    def hook(self, kind, obj, id=None, created=None, secret=SECRET):
        event = {'id': id or f'evt_{time.time_ns()}', 'type': kind, 'created': created or int(time.time()),
                 'data': {'object': obj}}
        payload = json.dumps(event)
        return self.http.post('/billing/webhook', content=payload,
                              headers={'Stripe-Signature': sign(payload, secret), 'Content-Type': 'application/json'})

    def row(self, uid=UID):
        return self.conn.execute('SELECT plan, status, stripe_customer_id, stripe_subscription_id, '
                                 'current_period_end IS NOT NULL FROM app.plans WHERE uid = %s', [uid]).fetchone()

    def subscribe(self, status='active', sub='sub_1', customer='cus_1', **kw):
        """Checkout finished: Stripe sends checkout.session.completed for a subscription in this status."""
        self.subs[sub] = {'id': sub, 'customer': customer, 'status': status,
                          'items': {'data': [{'current_period_end': int(time.time()) + 30 * 86400}]}}
        r = self.hook('checkout.session.completed', {'mode': 'subscription', 'client_reference_id': UID,
                                                     'customer': customer, 'subscription': sub}, **kw)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()['result']

    def spend(self, dollars, uid=UID, at=None):
        """A chat call that cost this much, at that time (default now)."""
        at = at or datetime.now(timezone.utc)
        turn = self.conn.execute('INSERT INTO traces.turns (uid, at) VALUES (%s, %s) RETURNING id', [uid, at]).fetchone()[0]
        self.conn.execute('INSERT INTO traces.llm_calls (turn_id, uid, seq, at, cost_usd) VALUES (%s, %s, 0, %s, %s)',
                          [turn, uid, at, dollars])


class OffTest(ServerTestCase):
    """No Stripe keys: billing is off and the chat works as before (allowance only), with no trial clock."""

    def test_feature_off_without_keys(self):
        for k in STRIPE_ENV:
            self.assertNotIn(k, os.environ)
        r = self.http.get('/billing/status', headers=self.h()).json()
        self.assertEqual((r['billing'], r['state'], r['open'], r['pay']), (False, 'open', True, None))
        self.assertEqual(self.http.post('/billing/checkout', headers=self.h()).status_code, 404)
        self.assertEqual(self.http.post('/billing/portal', headers=self.h()).status_code, 404)
        self.assertEqual(self.http.post('/billing/webhook', content='{}', headers={'Stripe-Signature': 'x'}).status_code, 503)
        chat._client = FakeClaude(message('end_turn', text('hi')))
        saved, chat.uncapped_uids = chat.uncapped_uids, lambda: set()
        try:
            self.assertEqual(self.http.post('/chat', json={'message': 'hi'}, headers=self.h()).status_code, 200)
        finally:
            chat.uncapped_uids = saved
        self.assertEqual(self.conn.execute('SELECT count(*) FROM app.plans').fetchone()[0], 0)  # no trial started

    def test_keys_without_postgres_stay_off(self):
        saved = os.environ.copy()
        os.environ.update(STRIPE_ENV)
        try:
            self.assertFalse(billing.enabled(object()))  # a Firestore client has no execute()
            self.assertTrue(billing.enabled(self.conn))
        finally:
            os.environ.clear()
            os.environ.update(saved)


class TrialTest(BillingTestCase):
    def test_first_seen_starts_the_free_week(self):
        s = self.status()
        self.assertEqual((s['billing'], s['plan'], s['state'], s['open'], s['trialDaysLeft']), (True, 'trial', 'trial', True, 7))
        self.assertEqual(s['left'], 1.0)
        self.assertFalse(s['canManage'])
        ends = self.conn.execute('SELECT trial_ends_at FROM app.plans WHERE uid = %s', [UID]).fetchone()[0]
        self.assertAlmostEqual((ends - datetime.now(timezone.utc)).total_seconds(), 7 * 86400, delta=60)
        self.assertEqual(self.status()['trialEndsAt'], s['trialEndsAt'])  # asking again doesn't restart it

    def test_waitlisted_account_starts_no_trial(self):
        chat.allowed_uids = lambda: {UID}
        s = self.status('other-token')
        self.assertEqual((s['state'], s['open']), ('waitlist', False))
        self.assertIsNone(self.row(OTHER))
        self.assertEqual(self.http.post('/billing/checkout', headers=self.h('other-token')).status_code, 403)

    def test_trial_end_pauses_the_coach_and_asks_for_the_card(self):
        self.status()
        self.conn.execute("UPDATE app.plans SET trial_ends_at = now() - interval '1 minute'")
        for i in range(2):
            self.conn.execute("INSERT INTO training.workouts (uid, doc_id, status, finished_at) VALUES "
                              "(%s, %s, 'done', now() - interval '1 day')", [UID, f'w{i}'])
        s = self.status()
        self.assertEqual((s['state'], s['open'], s['left']), ('trial_ended', False, 0.0))
        self.assertEqual(s['pay']['reason'], 'trial_ended')
        self.assertEqual(s['pay']['workouts'], 2)
        self.assertIn('You logged 2 workouts with Wilo this week', s['pay']['body'])
        self.assertIn('$10/mo', s['pay']['body'])
        chat._client = FakeClaude()
        r = self.chat()
        self.assertEqual(r.status_code, 402)
        self.assertEqual(r.json()['pay']['reason'], 'trial_ended')
        self.assertEqual(r.json()['coaching'], {'state': 'trial_ended', 'left': 0.0, 'open': False})
        self.assertEqual(chat._client.requests, [])  # never reached Claude
        # Tracking still works.
        self.assertEqual(self.http.get('/tracker/workouts', headers=self.h()).status_code, 200)

    def test_allowance_used_in_the_free_week_offers_to_pay_now(self):
        billing.ALLOWANCE['trial'] = 0.10
        self.status()
        self.spend(0.04)
        self.spend(0.03, at=datetime.now(timezone.utc) - timedelta(days=8))  # last week's doesn't count
        s = self.status()
        self.assertEqual((s['open'], s['left']), (True, 0.6))
        chat._client = FakeClaude(message('end_turn', text('ok')))
        r = self.chat()
        self.assertEqual(r.status_code, 200)
        self.assertIn('left', r.json()['coaching'])
        self.spend(0.06)
        r = self.chat()
        self.assertEqual(r.status_code, 402)
        self.assertEqual(r.json()['pay']['reason'], 'allowance')
        self.assertIn('back Monday', r.json()['error'])

    def test_uncapped_user_is_never_paused(self):
        chat.uncapped_uids = lambda: {UID}
        self.status()
        self.conn.execute("UPDATE app.plans SET trial_ends_at = now() - interval '1 day'")
        s = self.status()
        self.assertEqual((s['state'], s['open'], s['left']), ('uncapped', True, None))
        chat._client = FakeClaude(message('end_turn', text('hi')))
        r = self.chat()
        self.assertEqual(r.status_code, 200)
        self.assertNotIn('coaching', r.json())


class CheckoutAndPortalTest(BillingTestCase):
    def test_checkout_session(self):
        r = self.http.post('/billing/checkout', headers=self.h())
        self.assertEqual(r.json(), {'url': 'https://checkout.test/s'})
        p = self.calls['checkout'][0]
        self.assertEqual((p['client_reference_id'], p['customer_email']), (UID, 'someone@example.com'))
        self.assertEqual(p['success_url'], 'https://hiwilo.com/?billing=success')  # back to the page that asked
        self.assertEqual(self.http.post('/billing/checkout', headers={'Authorization': 'Bearer forged'}).status_code, 401)
        self.subscribe()
        self.assertEqual(self.http.post('/billing/checkout', headers=self.h()).status_code, 409)  # already paying

    def test_checkout_reuses_the_customer(self):
        self.subscribe()
        self.hook('customer.subscription.deleted', {'id': 'sub_1', 'customer': 'cus_1', 'status': 'canceled'})
        self.http.post('/billing/checkout', headers=self.h())
        self.assertEqual(self.calls['checkout'][0]['customer'], 'cus_1')

    def test_portal(self):
        self.assertEqual(self.http.post('/billing/portal', headers=self.h()).status_code, 404)  # no customer yet
        self.subscribe()
        self.assertTrue(self.status()['canManage'])
        r = self.http.post('/billing/portal', headers=self.h())
        self.assertEqual(r.json(), {'url': 'https://portal.test/s'})
        self.assertEqual(self.calls['portal'], [{'customer': 'cus_1', 'return_url': 'https://hiwilo.com/'}])

    def test_stripe_down_is_a_502_not_a_crash(self):
        def boom(p):
            raise RuntimeError('stripe unreachable')
        billing.create_checkout = boom
        self.assertEqual(self.http.post('/billing/checkout', headers=self.h()).status_code, 502)


class WebhookTest(BillingTestCase):
    def test_signature_is_checked(self):
        r = self.hook('checkout.session.completed', {'mode': 'subscription', 'client_reference_id': UID},
                      secret='whsec_wrong')
        self.assertEqual(r.status_code, 400)
        r = self.http.post('/billing/webhook', content='{}', headers={})
        self.assertEqual(r.status_code, 400)
        self.assertIsNone(self.row())

    def test_paid_lifecycle(self):
        self.status()
        self.conn.execute("UPDATE app.plans SET trial_ends_at = now() - interval '1 minute'")
        self.assertEqual(self.subscribe(), 'done')
        self.assertEqual(self.row(), ('solo', 'active', 'cus_1', 'sub_1', True))
        s = self.status()
        self.assertEqual((s['state'], s['plan'], s['open'], s['pay']), ('paid', 'solo', True, None))
        # The card fails: Stripe retries, the coach stays on, the tracker can say "update your card".
        self.assertEqual(self.hook('invoice.payment_failed', {'customer': 'cus_1'}).json()['result'], 'done')
        s = self.status()
        self.assertEqual((s['state'], s['pastDue'], s['open']), ('paid', True, True))
        self.hook('customer.subscription.updated', {'id': 'sub_1', 'customer': 'cus_1', 'status': 'active',
                                                    'metadata': {'uid': UID}})
        self.assertFalse(self.status()['pastDue'])
        # Cancelled: the coach pauses and the pay screen says welcome back.
        self.hook('customer.subscription.deleted', {'id': 'sub_1', 'customer': 'cus_1', 'status': 'canceled'})
        s = self.status()
        self.assertEqual((s['state'], s['open'], s['pay']['reason']), ('lapsed', False, 'lapsed'))
        self.assertTrue(s['canManage'])

    def test_events_are_idempotent_and_stale_ones_change_nothing(self):
        self.subscribe(id='evt_same')
        self.assertEqual(self.subscribe(id='evt_same'), 'duplicate')
        self.assertEqual(self.conn.execute('SELECT count(*) FROM app.stripe_events').fetchone()[0], 1)
        now = int(time.time())
        r = self.hook('customer.subscription.updated', {'id': 'sub_1', 'customer': 'cus_1', 'status': 'past_due'},
                      created=now + 10)
        self.assertEqual(r.json()['result'], 'done')
        old = self.hook('customer.subscription.updated', {'id': 'sub_1', 'customer': 'cus_1', 'status': 'active'},
                        created=now - 100)
        self.assertEqual(old.json()['result'], 'stale')
        self.assertEqual(self.row()[1], 'past_due')

    def test_an_old_subscription_ending_does_not_cancel_the_new_one(self):
        self.subscribe(sub='sub_new')
        r = self.hook('customer.subscription.deleted', {'id': 'sub_old', 'customer': 'cus_1', 'status': 'canceled',
                                                        'metadata': {'uid': UID}})
        self.assertEqual(r.json()['result'], 'stale')
        self.assertEqual(self.row()[1:4], ('active', 'cus_1', 'sub_new'))

    def test_unknown_customer_and_other_events_are_acknowledged(self):
        self.assertEqual(self.hook('invoice.payment_failed', {'customer': 'cus_nobody'}).json()['result'], 'no user')
        self.assertEqual(self.hook('charge.refunded', {}).json()['result'], 'ignored')
        self.assertEqual(self.hook('checkout.session.completed', {'mode': 'payment'}).json()['result'], 'ignored')

    def test_paying_restarts_the_weeks_meter(self):
        billing.ALLOWANCE.update(trial=0.10, solo=0.10)
        self.status()
        self.spend(0.20, at=datetime.now(timezone.utc) - timedelta(minutes=5))
        self.assertFalse(self.status()['open'])  # used up in the free week
        self.subscribe()
        s = self.status()
        self.assertEqual((s['state'], s['open'], s['left']), ('paid', True, 1.0))  # what they used before paying
        self.spend(0.10)
        s = self.status()
        self.assertEqual((s['open'], s['message'], s['pay']), (False, billing.WEEK_USED, None))  # paid: back Monday

    def test_webhook_for_a_user_billing_never_saw(self):
        self.assertEqual(self.subscribe(), 'done')  # makes the user's rows
        self.assertEqual(self.row()[:2], ('solo', 'active'))
        self.assertEqual(self.conn.execute('SELECT count(*) FROM app.users WHERE uid = %s', [UID]).fetchone()[0], 1)


class CardUpFrontTest(BillingTestCase):
    def setUp(self):
        super().setUp()
        os.environ['WILO_TRIAL_REQUIRES_CARD'] = 'true'

    def test_card_first_then_stripe_trial(self):
        s = self.status()
        self.assertEqual((s['state'], s['open'], s['pay']['reason'], s['pay']['button']),
                         ('needs_card', False, 'needs_card', 'Start free week'))
        self.assertIsNone(self.row())  # no free week of our own
        self.http.post('/billing/checkout', headers=self.h())
        self.assertEqual(self.calls['checkout'][0]['subscription_data']['trial_period_days'], 7)
        self.subscribe(status='trialing')
        billing.ALLOWANCE.update(trial=0.10, solo=5)
        self.spend(0.10)
        s = self.status()
        self.assertEqual((s['state'], s['open']), ('paid', False))  # Stripe's trial gets the trial allowance



class GetSubscriptionTest(unittest.TestCase):
    def test_decimal_amounts_from_stripe_python_17(self):
        # Found testing against real Stripe (test mode): checkout.session.completed answered 500.
        import decimal
        import stripe
        from wilo import billing

        class Sub:
            def to_dict(self):
                return {'status': 'active', 'items': {'data': [{'price': {'unit_amount_decimal': decimal.Decimal('1000')}}]}}
        saved = stripe.Subscription.retrieve
        stripe.Subscription.retrieve = lambda *a, **k: Sub()
        from unittest import mock
        try:
            with mock.patch.dict(os.environ, {'STRIPE_SECRET_KEY': 'sk_test_x'}):
                sub = billing.get_subscription('sub_1')
        finally:
            stripe.Subscription.retrieve = saved
        self.assertEqual(sub['status'], 'active')
        self.assertEqual(sub['items']['data'][0]['price']['unit_amount_decimal'], '1000')


if __name__ == '__main__':
    unittest.main()
