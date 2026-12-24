"""Tests for wilo/plans.py: the free week, the monthly subscription and what they allow. Apple's signature check is the
library's; here the transactions are already checked, except in SignatureTest."""

import os
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

from test_chat import ME, OTHER, ChatTest as _ChatTest, message, text

from wilo import chat, plans

NOW = datetime.now(timezone.utc)


def bought(id='sub1', start=NOW - timedelta(days=1), days=30, trial=False, env='Production', product=plans.PRODUCT, **over):
    ms = lambda d: int(d.timestamp() * 1000)
    return NS(**{'productId': product, 'originalTransactionId': id, 'purchaseDate': ms(start),
                 'expiresDate': ms(start + timedelta(days=days)), 'revocationDate': None, 'signedDate': ms(start),
                 'environment': NS(value=env), 'offerDiscountType': NS(value='FREE_TRIAL') if trial else None, **over})


class PlanTest(_ChatTest):
    def setUp(self):
        super().setUp()
        self.sent = {}
        for p in (unittest.mock.patch.dict(os.environ, {'WILO_PAYWALL': '1'}),
                  unittest.mock.patch.object(plans, 'decode', lambda s: self.sent.get(s)),
                  unittest.mock.patch.object(chat, 'open_to_all', lambda: True),
                  unittest.mock.patch.object(chat, 'uncapped_uids', set)):
            p.start()
            self.addCleanup(p.stop)

    def send(self, *ts, token='my-token'):
        self.sent = {f't{i}': t for i, t in enumerate(ts)}
        return self.http.post('/plan', json={'transactions': list(self.sent)}, headers={'Authorization': f'Bearer {token}'})

    def plan(self, token='my-token'):
        return self.http.get('/plan', headers={'Authorization': f'Bearer {token}'}).json()

    def spend(self, dollars, at=NOW, uid=ME):
        turn = self.conn.execute("INSERT INTO traces.turns (uid, at) VALUES (%s, %s) RETURNING id", [uid, at]).fetchone()[0]
        self.conn.execute('INSERT INTO traces.llm_calls (turn_id, seq, uid, at, cost_usd) VALUES (%s, 0, %s, %s, %s)', [turn, uid, at, dollars])

    def ask(self, **k):
        self.claude(message('end_turn', text('ok')))
        return self.post({'message': 'hi'}, **k)

    def test_no_subscription_no_coach(self):
        self.assertEqual(self.plan(), {'needed': True, 'active': False, 'trial': False, 'until': None})
        r = self.ask()
        self.assertEqual((r.status_code, r.json()['error']), (402, plans.NEEDS_PLAN))

    def test_paywall_off_changes_nothing(self):
        with unittest.mock.patch.dict(os.environ, {'WILO_PAYWALL': '0'}):
            self.assertFalse(self.plan()['needed'])
            self.assertEqual(self.ask().status_code, 200)

    def test_free_week_then_paid(self):
        r = self.send(bought(days=7, trial=True))
        self.assertTrue(r.json()['active'] and r.json()['trial'])
        self.assertEqual(self.ask().status_code, 200)
        self.spend(plans.TRIAL_LIMIT)
        self.assertEqual(self.ask().json()['error'], plans.TRIAL_USED)
        self.send(bought(start=NOW + timedelta(seconds=1)))   # it renews as a paid month: a fresh allowance
        self.assertFalse(self.plan()['trial'])
        self.assertEqual(self.ask().status_code, 200)

    def test_monthly_allowance(self):
        self.send(bought())
        self.spend(100, NOW - timedelta(days=5))   # before this period: doesn't count
        self.assertEqual(self.ask().status_code, 200)
        self.spend(plans.PLAN_LIMIT)
        r = self.ask()
        self.assertEqual(r.status_code, 402)
        self.assertIn("this month's coaching", r.json()['error'])

    def test_sandbox_counts_real_days(self):
        self.send(bought(env='Sandbox'))
        self.spend(plans.PLAN_LIMIT, NOW - timedelta(days=5))
        self.assertEqual(self.ask().status_code, 402)

    def test_ended_and_refunded(self):
        self.send(bought(start=NOW - timedelta(days=32), days=30))
        self.assertFalse(self.plan()['active'])
        self.send(bought(id='sub2'))
        self.assertTrue(self.plan()['active'])
        later = int((NOW + timedelta(hours=1)).timestamp() * 1000)
        self.send(bought(id='sub2', revocationDate=later, signedDate=later))
        self.assertFalse(self.plan()['active'])
        self.send(bought(id='sub2'))   # the older news again: still refunded
        self.assertFalse(self.plan()['active'])

    def test_one_subscription_one_account(self):
        self.send(bought())
        r = self.send(bought(), token='other-token')
        self.assertEqual((r.status_code, r.json()['error']), (409, plans.OTHER_ACCOUNT))
        self.assertFalse(self.plan('other-token')['active'])
        self.assertTrue(self.plan()['active'])

    def test_unknown_or_wrong_transactions_do_nothing(self):
        self.assertFalse(self.send(None, bought(product='something.else')).json()['active'])
        for body in ({}, {'transactions': 'x'}, {'transactions': [1]}, {'transactions': ['t'] * 11}):
            r = self.http.post('/plan', json=body, headers={'Authorization': 'Bearer my-token'})
            self.assertEqual(r.status_code, 400)
        self.assertEqual(self.http.get('/plan').status_code, 401)

    def test_free_accounts(self):
        with unittest.mock.patch.dict(os.environ, {'WILO_FREE_UIDS': f'x, {OTHER}'}):
            self.assertFalse(self.plan('other-token')['needed'])
            self.assertEqual(self.ask(token='other-token').status_code, 200)
            self.spend(plans.PLAN_LIMIT, uid=OTHER)
            self.assertEqual(self.ask(token='other-token').status_code, 402)


for name in dir(_ChatTest):   # only PlanTest's own tests here; the chat's run in test_chat
    if name.startswith('test_'):
        setattr(PlanTest, name, None)
del _ChatTest


class SignatureTest(unittest.TestCase):
    def test_apples_root_is_apples(self):
        from cryptography import x509
        from cryptography.hazmat.primitives.hashes import SHA256
        cert = x509.load_pem_x509_certificate(plans.ROOT.read_bytes())
        # Apple's published fingerprint for Apple Root CA - G3
        self.assertEqual(cert.fingerprint(SHA256()).hex(), '63343abfb89a6a03ebb57e9b3f5fa7be7c4f5c756f3017b3a8c488c3653e9179')

    def test_a_made_up_transaction_is_refused(self):
        import jwt
        from cryptography.hazmat.primitives.asymmetric import ec
        forged = jwt.encode({'productId': plans.PRODUCT, 'bundleId': plans.BUNDLE, 'environment': 'Production'},
                            ec.generate_private_key(ec.SECP256R1()), algorithm='ES256', headers={'x5c': ['a', 'b', 'c']})
        for bad in ('', 'nonsense', 'a.b.c', forged):
            self.assertIsNone(plans.decode(bad))


if __name__ == '__main__':
    unittest.main()
