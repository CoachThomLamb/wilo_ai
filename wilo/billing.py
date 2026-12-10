"""
Paid plans (#248): the solo plan with Stripe, and the weekly coaching allowance that replaced the flat lifetime
spend cap. Tracking always works; only the coach chat pauses when a user may not chat.

Plans: a free week with full coaching (no card), then Wilo Solo at $10/mo. The ask for a card comes at the moment of
value: when the free week ends, or sooner if the week's coaching allowance runs out. Coach plans ('coach_free',
'coach') wait on #244; app.plans' `plan` column and ALLOWANCE are where they go.

The allowance is cost-weighted: what the user's chat cost us this week (traces.llm_calls.cost_usd, #143), against
the plan's dollars a week. Users never see dollars, only "coaching left this week". The week starts Monday 00:00
(WILO_TZ). After paying, the week counts from the payment, so paying always opens the chat at once.

Off by default. Billing is on only with STRIPE_SECRET_KEY and STRIPE_PRICE_SOLO set and the app on Postgres
(WILO_DATABASE_URL). Off, nobody's free week starts or ends and nobody is asked to pay: every invited user has the
trial allowance each week, and when it's used up the coach is back Monday. Uncapped users (WILO_CHAT_UNCAPPED) and
the invite list (WILO_CHAT_UIDS) work as before, on or off.

    GET  /billing/status    what the tracker shows: {billing, plan, state, open, left (0-1 or null), trialEndsAt,
                            trialDaysLeft, canManage, pastDue, message (when closed), pay (when a card would open it)}
    POST /billing/checkout  {"url"}: a Stripe Checkout page for Wilo Solo (subscription mode, client_reference_id =
                            uid, the user's Stripe customer if we know it). 409 if they already pay
    POST /billing/portal    {"url"}: Stripe's Customer Portal ("Manage billing": card, invoices, cancel)
    POST /billing/webhook   Stripe → us, signature checked (STRIPE_WEBHOOK_SECRET). Sets app.plans from
                            checkout.session.completed, customer.subscription.created/updated/deleted and
                            invoice.payment_failed. Each event id is handled once (app.stripe_events), and an event
                            older than the last one applied to a user changes nothing.

States (standing()): open (billing off), uncapped, trial (free week), paid (solo, Stripe status active / trialing /
past_due: Stripe retries a failed card for a while, so a failed payment doesn't cut coaching at once), trial_ended,
needs_card (WILO_TRIAL_REQUIRES_CARD: no free week without a card), lapsed (cancelled or unpaid), waitlist.

Env: STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET, STRIPE_PRICE_SOLO (Stripe ids, Render dashboard; sk_test_ keys work
the same), WILO_TRIAL_DAYS (default 7), WILO_TRIAL_REQUIRES_CARD (default off: card up front for a split test; the
free week is then Stripe's subscription trial, subscription_data.trial_period_days), WILO_ALLOWANCE_TRIAL and
WILO_ALLOWANCE_SOLO (dollars of coaching a week, default 1.00 each; a daily user like Thom costs about $1/week, a keen client up to $0.81),
WILO_APP_URL (where Stripe sends people back when the request has no tracker Origin; default https://hiwilo.com).
"""

import json
import math
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from wilo import data as wilo_data

_pg = wilo_data._pg
TZ = ZoneInfo(os.environ.get('WILO_TZ', 'America/Toronto'))
TRIAL_DAYS = int(os.environ.get('WILO_TRIAL_DAYS', 7))
ALLOWANCE = {'trial': float(os.environ.get('WILO_ALLOWANCE_TRIAL', 1.0)),
             'solo': float(os.environ.get('WILO_ALLOWANCE_SOLO', 1.0))}
PAID = ('active', 'trialing', 'past_due')  # Stripe subscription statuses that keep the coach on
PRICE_TEXT = '$10/mo'  # copy only: the real price is STRIPE_PRICE_SOLO in Stripe
APP_URL = os.environ.get('WILO_APP_URL', 'https://hiwilo.com')
EVENTS = ('checkout.session.completed', 'customer.subscription.created', 'customer.subscription.updated',
          'customer.subscription.deleted', 'invoice.payment_failed')

# The words. Short on purpose: Thom edits them.
WEEK_USED = "You've used this week's coaching. Wilo is back Monday. Your workouts and tracking work as always."
PAY_COPY = {
    'trial_ended': ('Your free week is up', 'Keep going for {price}.'),
    'allowance': ("You've used this week's free coaching", 'Keep going now for {price}, or Wilo is back Monday.'),
    'needs_card': ('Start your free week', '7 days of coaching free, then {price}. Cancel anytime.'),
    'lapsed': ('Welcome back', 'Pick up where you left off for {price}.'),
}
PAY_BUTTON = {'needs_card': 'Start free week'}  # default: 'Keep going'


def secret_key():
    return os.environ.get('STRIPE_SECRET_KEY') or None


def price():
    return os.environ.get('STRIPE_PRICE_SOLO') or None


def requires_card():
    return os.environ.get('WILO_TRIAL_REQUIRES_CARD', '').strip().lower() in ('1', 'true', 'yes', 'on')


def enabled(db):
    """Billing on: Stripe keys set and the app on Postgres. Off, nothing here charges or starts a trial."""
    return bool(secret_key() and price() and _pg(db))


def week_start(now):
    """Monday 00:00 of this week in WILO_TZ: when the weekly allowance starts again."""
    local = now.astimezone(TZ)
    return (local - timedelta(days=local.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)


def spend_key(uid, now):
    """Firestore only: the doc that adds up this week's chat cost (chat_spend/{uid}_{monday})."""
    return f'{uid}_{week_start(now):%Y-%m-%d}'


def used(db, uid, since, now):
    """Dollars of coaching this user has used since then. Postgres: the traces. Firestore: this week's total."""
    if _pg(db):
        return float(db.execute('SELECT coalesce(sum(cost_usd), 0) FROM traces.llm_calls WHERE uid = %s AND at >= %s',
                                [uid, since]).fetchone()[0])
    snap = db.collection('chat_spend').document(spend_key(uid, now)).get()
    return float((snap.to_dict() or {}).get('usd', 0)) if snap.exists else 0.0


def _iso(t):
    return t.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z') if t else None


def standing(db, uid, now, uncapped=False):
    """Where the user stands: may they chat, how much coaching is left this week, what to ask them to pay.
    With billing on, a user seen for the first time starts their free week here (unless a card comes first)."""
    out = {'billing': enabled(db), 'plan': None, 'state': 'open', 'open': True, 'left': None, 'trialEndsAt': None,
           'trialDaysLeft': None, 'canManage': False, 'pastDue': False, 'message': None, 'pay': None}
    if uncapped:
        out['state'] = 'uncapped'
    week = week_start(now)
    row, since, allowance = None, week, ALLOWANCE['trial']
    if out['billing']:
        first = None if requires_card() else now + timedelta(days=TRIAL_DAYS)
        row = wilo_data.plan_state(db, uid, trial_ends=first)
        out['canManage'] = bool(row and row['stripe_customer_id'])
        out['plan'] = row['plan'] if row else None
    if uncapped:
        return out
    if row is not None:
        status = row['status']
        out['pastDue'] = status == 'past_due'
        if row['plan'] != 'trial' and status in PAID:
            out['state'] = 'paid'
            allowance = ALLOWANCE['trial' if status == 'trialing' else row['plan']]
            if row['paid_since'] and row['paid_since'] > since:
                since = row['paid_since']
        elif row['plan'] != 'trial' or status is not None:
            out['state'] = 'lapsed'  # had a subscription; it's cancelled, unpaid or never went through
        else:
            out['trialEndsAt'] = _iso(row['trial_ends_at'])
            if now >= row['trial_ends_at']:
                out['state'] = 'trial_ended'
            else:
                out['state'] = 'trial'
                out['trialDaysLeft'] = math.ceil((row['trial_ends_at'] - now) / timedelta(days=1))
    elif out['billing']:
        out['state'] = 'needs_card'
    if out['state'] in ('trial_ended', 'needs_card', 'lapsed'):
        out.update(open=False, left=0.0)
        out['pay'] = pay(db, uid, out['state'], now)
        out['message'] = ' '.join(out['pay'][k] for k in ('title', 'body'))
        return out
    spent = used(db, uid, since, now)
    out['left'] = round(max(0.0, 1 - spent / allowance), 3) if allowance > 0 else 0.0
    if spent >= allowance:
        out['open'] = False
        if out['state'] == 'trial':
            out['pay'] = pay(db, uid, 'allowance', now)
            out['message'] = ' '.join(out['pay'][k] for k in ('title', 'body'))
        else:
            out['message'] = WEEK_USED
    return out


def pay(db, uid, reason, now):
    """The pay screen: why, a title, a line that points at what they've done, and the button."""
    title, body = PAY_COPY[reason]
    n = wilo_data.done_since(db, uid, now - timedelta(days=7)) if _pg(db) else 0
    done = f"You logged {n} workout{'s' if n != 1 else ''} with Wilo this week. " if n and reason != 'needs_card' else ''
    return {'reason': reason, 'title': title, 'body': done + body.format(price=PRICE_TEXT), 'workouts': n,
            'button': PAY_BUTTON.get(reason, 'Keep going')}


# ---- Stripe ------------------------------------------------------------------------------------------------------
# The three calls out to Stripe, one function each, so the tests can stand in for them.

def create_checkout(params):
    import stripe
    return stripe.checkout.Session.create(api_key=secret_key(), **params)


def create_portal(params):
    import stripe
    return stripe.billing_portal.Session.create(api_key=secret_key(), **params)


def get_subscription(sub_id):
    """The subscription as plain JSON. stripe-python 17 gives decimal amounts as Decimal, which json can't write: as
    strings (only status and dates are read)."""
    import stripe
    sub = stripe.Subscription.retrieve(sub_id, api_key=secret_key()).to_dict()
    return json.loads(json.dumps(sub, default=str))


def verify(payload, signature):
    """The event, as plain JSON, if Stripe signed it with STRIPE_WEBHOOK_SECRET; raises otherwise."""
    import stripe
    stripe.Webhook.construct_event(payload, signature, os.environ['STRIPE_WEBHOOK_SECRET'])
    return json.loads(payload)


def checkout_params(row, uid, email, origin):
    """What Checkout gets for Wilo Solo. With WILO_TRIAL_REQUIRES_CARD, someone who never had a subscription gets
    the free week as Stripe's subscription trial."""
    params = {'mode': 'subscription', 'line_items': [{'price': price(), 'quantity': 1}],
              'client_reference_id': uid, 'metadata': {'uid': uid},
              'subscription_data': {'metadata': {'uid': uid}},
              'success_url': f'{origin}/?billing=success', 'cancel_url': f'{origin}/?billing=cancel'}
    if row and row['stripe_customer_id']:
        params['customer'] = row['stripe_customer_id']
    elif email:
        params['customer_email'] = email
    if requires_card() and not (row and (row['stripe_subscription_id'] or row['status'])):
        params['subscription_data']['trial_period_days'] = TRIAL_DAYS
    return params


def _when(ts):
    return datetime.fromtimestamp(ts, timezone.utc) if isinstance(ts, (int, float)) else None


def period_end(sub):
    """current_period_end: on the subscription in older API versions, on its items since 2025-03-31."""
    end = sub.get('current_period_end')
    if end is None:
        items = (sub.get('items') or {}).get('data') or []
        end = max((i.get('current_period_end') or 0 for i in items), default=None) or None
    return _when(end)


def _id(v):
    return v.get('id') if isinstance(v, dict) else v


def apply_event(conn, event, now):
    """One verified Stripe event → app.plans. Returns what happened ('done', 'duplicate', 'ignored', 'stale', or
    'no user'). One transaction: the event id is only marked handled if its change lands."""
    kind, obj = event.get('type'), (event.get('data') or {}).get('object') or {}
    if kind not in EVENTS:
        return 'ignored'
    at = _when(event.get('created')) or now
    with conn.transaction():
        if conn.execute('INSERT INTO app.stripe_events (id, type) VALUES (%s, %s) ON CONFLICT DO NOTHING',
                        [event['id'], kind]).rowcount == 0:
            return 'duplicate'
        if kind == 'checkout.session.completed':
            if obj.get('mode') != 'subscription':
                return 'ignored'
            uid = obj.get('client_reference_id') or (obj.get('metadata') or {}).get('uid')
            sub_id = _id(obj.get('subscription'))
            if not uid or not sub_id:
                return 'no user'
            sub = obj['subscription'] if isinstance(obj.get('subscription'), dict) else get_subscription(sub_id)
            fields = {'plan': 'solo', 'stripe_customer_id': _id(obj.get('customer')) or _id(sub.get('customer')),
                      'stripe_subscription_id': sub_id, 'status': sub.get('status'),
                      'current_period_end': period_end(sub), 'paid_since': at}
            return 'done' if wilo_data.set_plan(conn, uid, fields, now, at) else 'stale'
        if kind.startswith('customer.subscription.'):
            sub_id, customer = obj.get('id'), _id(obj.get('customer'))
            uid = (obj.get('metadata') or {}).get('uid') or wilo_data.plan_uid(conn, customer, sub_id)
            if not uid:
                return 'no user'
            row = wilo_data.plan_state(conn, uid)
            status = 'canceled' if kind.endswith('.deleted') else obj.get('status')
            if row and row['stripe_subscription_id'] not in (None, sub_id) and row['status'] in PAID \
                    and status not in PAID:
                return 'stale'  # an old subscription ending: the user has a newer one that is live
            fields = {'plan': 'solo', 'stripe_customer_id': customer, 'stripe_subscription_id': sub_id,
                      'status': status, 'current_period_end': period_end(obj)}
            return 'done' if wilo_data.set_plan(conn, uid, fields, now, at) else 'stale'
        # invoice.payment_failed: Stripe retries the card; coaching stays on while past_due (PAID)
        uid = wilo_data.plan_uid(conn, _id(obj.get('customer')))
        row = uid and wilo_data.plan_state(conn, uid)
        if not row:
            return 'no user'
        if row['status'] not in ('active', 'trialing'):
            return 'ignored'
        return 'done' if wilo_data.set_plan(conn, uid, {'status': 'past_due'}, now, at) else 'stale'


def add_billing_routes(s):
    import anyio
    from starlette.responses import JSONResponse, Response
    from wilo import chat, mcp_server as srv

    def origin(request):
        o = request.headers.get('origin', '')
        return o if chat.ORIGIN.fullmatch(o) else APP_URL

    def signed_in(path):
        """A tracker route: handler(request, uid, claims, db, headers) → a response. 404 while billing is off."""
        def wrap(handler):
            @s.custom_route(path, methods=['POST', 'OPTIONS'])
            async def endpoint(request):
                headers = chat.cors(request)
                if request.method == 'OPTIONS':
                    return Response(status_code=204, headers=headers)
                claims = chat.verified_token(request)
                if claims is None:
                    return JSONResponse({'error': 'sign in again'}, status_code=401, headers=headers)
                uid, db = claims['uid'], srv.store()
                if not enabled(db):
                    return JSONResponse({'error': 'billing is off'}, status_code=404, headers=headers)
                if not chat.may_chat(uid):
                    return JSONResponse({'error': chat.WAITLIST_REPLY}, status_code=403, headers=headers)
                return await handler(request, uid, claims, db, headers)
            return endpoint
        return wrap

    @s.custom_route('/billing/status', methods=['GET', 'OPTIONS'])
    async def status(request):
        headers = chat.cors(request)
        if request.method == 'OPTIONS':
            return Response(status_code=204, headers=headers)
        uid = chat.verified_uid(request)
        if uid is None:
            return JSONResponse({'error': 'sign in again'}, status_code=401, headers=headers)
        db, now = srv.store(), datetime.now(timezone.utc)
        if not chat.may_chat(uid):  # no free week ticking for someone who can't chat yet
            return JSONResponse({'billing': enabled(db), 'state': 'waitlist', 'open': False,
                                 'message': chat.WAITLIST_REPLY}, headers=headers)
        return JSONResponse(standing(db, uid, now, uncapped=uid in chat.uncapped_uids()), headers=headers)

    @signed_in('/billing/checkout')
    async def checkout(request, uid, claims, db, headers):
        now = datetime.now(timezone.utc)
        st = standing(db, uid, now)
        if st['state'] == 'paid':
            return JSONResponse({'error': "you're already on Wilo Solo"}, status_code=409, headers=headers)
        params = checkout_params(wilo_data.plan_state(db, uid), uid, claims.get('email'), origin(request))
        try:
            session = await anyio.to_thread.run_sync(create_checkout, params)
        except Exception as err:
            print(f'billing: checkout failed {err!r}', flush=True)
            return JSONResponse({'error': "couldn't start checkout; try again in a minute"}, status_code=502,
                                headers=headers)
        return JSONResponse({'url': session['url']}, headers=headers)

    @signed_in('/billing/portal')
    async def portal(request, uid, claims, db, headers):
        row = wilo_data.plan_state(db, uid)
        if not row or not row['stripe_customer_id']:
            return JSONResponse({'error': 'no billing account yet'}, status_code=404, headers=headers)
        try:
            session = await anyio.to_thread.run_sync(
                create_portal, {'customer': row['stripe_customer_id'], 'return_url': f'{origin(request)}/'})
        except Exception as err:
            print(f'billing: portal failed {err!r}', flush=True)
            return JSONResponse({'error': "couldn't open billing; try again in a minute"}, status_code=502,
                                headers=headers)
        return JSONResponse({'url': session['url']}, headers=headers)

    @s.custom_route('/billing/webhook', methods=['POST'])
    async def webhook(request):
        db = srv.store()
        if not (enabled(db) and os.environ.get('STRIPE_WEBHOOK_SECRET')):
            return JSONResponse({'error': 'billing is off'}, status_code=503)
        payload = await request.body()
        try:
            event = verify(payload, request.headers.get('stripe-signature'))
        except Exception:
            return JSONResponse({'error': 'bad signature'}, status_code=400)
        result = await anyio.to_thread.run_sync(lambda: apply_event(srv.store(), event, datetime.now(timezone.utc)))
        print(f"billing: {event.get('type')} {event.get('id')} {result}", flush=True)
        return JSONResponse({'ok': True, 'result': result})
