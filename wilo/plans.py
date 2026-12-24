"""
Who has paid (#280): the free week and the monthly subscription, sold in the iPhone app with Apple in-app purchase.

The app sends Apple's signed transactions; this checks the signature against Apple's root certificate (certs/), so a
phone can't make one up, and keeps the current period in app.subscriptions. The coach (wilo/chat.py) asks allowance()
before each message. Only the coach costs us money, so only the coach is refused here: saving a workout never is.

    GET  /plan   {"needed", "active", "trial", "until"}: needed is false while the paywall is off, or for a free account
    POST /plan   {"transactions": [<signed transaction>, ...]} -> the same, or 409 when another account has it

Env: WILO_PAYWALL (1: a subscription is needed; default off, the lifetime cap in chat.py applies), WILO_FREE_UIDS
(accounts that never pay, comma-separated), WILO_PLAN_LIMIT and WILO_TRIAL_LIMIT (dollars of coaching per paid month,
default 2.50, and in the free week, default 1).
"""

import base64
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

BUNDLE, APPLE_ID, PRODUCT = 'com.hiwilo.wilo', 6848195908, 'com.hiwilo.wilo.monthly'
ROOT = Path(__file__).resolve().parent / 'certs' / 'AppleRootCA-G3.pem'
PLAN_LIMIT = float(os.environ.get('WILO_PLAN_LIMIT', 2.5))
TRIAL_LIMIT = float(os.environ.get('WILO_TRIAL_LIMIT', 1))
# A renewal reaches us when the app next opens, so a period that just ended still counts for a day.
GRACE = timedelta(days=1)
MAX_SENT = 10

NEEDS_PLAN = 'Your coach needs a Wilo subscription. Start it in the Wilo iPhone app. Your workouts are all saved.'
TRIAL_USED = "That's all the coaching in your free week. It picks up again when your subscription starts. You can still track workouts."
OTHER_ACCOUNT = "This Apple subscription is already used by another Wilo account. Sign in with that one."


class OtherAccount(Exception):
    pass


def paywall():
    return os.environ.get('WILO_PAYWALL') == '1'


def free_uids():
    return {u.strip() for u in os.environ.get('WILO_FREE_UIDS', '').split(',') if u.strip()}


_verifiers = None


def decode(signed):
    """A signed transaction's contents once Apple's signature, the app and the environment check out; else None.
    Sandbox counts too: TestFlight and App Review buy there."""
    global _verifiers
    from appstoreserverlibrary.models.Environment import Environment
    from appstoreserverlibrary.signed_data_verifier import SignedDataVerifier, VerificationException
    if _verifiers is None:
        root = base64.b64decode(''.join(ROOT.read_text().split('-----')[2].split()))
        _verifiers = [SignedDataVerifier([root], False, env, BUNDLE, APPLE_ID)
                      for env in (Environment.PRODUCTION, Environment.SANDBOX)]
    for v in _verifiers:
        try:
            return v.verify_and_decode_transaction(signed)
        except VerificationException:
            continue
    return None


def _at(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc) if ms else None


def record(conn, uid, t):
    """Keep one checked transaction. Raises OtherAccount when the subscription is another account's."""
    if t.productId != PRODUCT or not t.expiresDate or not t.originalTransactionId:
        return
    trial = getattr(t.offerDiscountType, 'value', None) == 'FREE_TRIAL'
    with conn.transaction():
        conn.execute(
            'INSERT INTO app.subscriptions AS s (original_transaction_id, uid, product_id, environment, trial, period_start, '
            'expires_at, revoked_at, signed_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) '
            'ON CONFLICT (original_transaction_id) DO UPDATE SET trial = EXCLUDED.trial, period_start = EXCLUDED.period_start, '
            'expires_at = EXCLUDED.expires_at, revoked_at = EXCLUDED.revoked_at, signed_at = EXCLUDED.signed_at, '
            'updated_at = now() WHERE s.uid = EXCLUDED.uid AND s.period_start <= EXCLUDED.period_start '
            'AND s.signed_at <= EXCLUDED.signed_at',
            [t.originalTransactionId, uid, t.productId, t.environment.value, trial, _at(t.purchaseDate), _at(t.expiresDate),
             _at(t.revocationDate), _at(t.signedDate)])
        owner = conn.execute('SELECT uid FROM app.subscriptions WHERE original_transaction_id = %s',
                             [t.originalTransactionId]).fetchone()[0]
    if owner != uid:
        raise OtherAccount


def subscription(conn, uid, now):
    """The user's running period: (trial, period_start, expires_at, environment), or None."""
    return conn.execute('SELECT trial, period_start, expires_at, environment FROM app.subscriptions WHERE uid = %s AND '
                        'revoked_at IS NULL AND expires_at > %s ORDER BY expires_at DESC LIMIT 1', [uid, now - GRACE]).fetchone()


def status(conn, uid, now, free):
    sub = subscription(conn, uid, now)
    return {'needed': paywall() and not free, 'active': sub is not None, 'trial': bool(sub and sub[0]),
            'until': sub[2].isoformat() if sub else None}


def _spent_since(conn, uid, since):
    return float(conn.execute('SELECT coalesce(sum(cost_usd), 0) FROM traces.llm_calls WHERE uid = %s AND at >= %s',
                              [uid, since]).fetchone()[0])


def allowance(conn, uid, now):
    """With the paywall on: why the coach can't answer now, or None when it can."""
    month_ago = now - timedelta(days=30)
    if uid in free_uids():
        return None if _spent_since(conn, uid, month_ago) < PLAN_LIMIT else month_used(None)
    sub = subscription(conn, uid, now)
    if sub is None:
        return NEEDS_PLAN
    trial, start, until, environment = sub
    if trial:
        return None if _spent_since(conn, uid, start) < TRIAL_LIMIT else TRIAL_USED
    # A sandbox month lasts minutes, so its allowance would start over all day: count 30 real days there.
    start = month_ago if environment != 'Production' else start
    return None if _spent_since(conn, uid, start) < PLAN_LIMIT else month_used(until)


def month_used(until):
    when = f'It starts again on {until:%B} {until.day}.' if until else 'It comes back over the next few weeks.'
    return f"You've used all of this month's coaching. {when} You can still track workouts."


def add_plan_routes(s):
    import anyio
    from starlette.responses import JSONResponse, Response
    from wilo import chat, mcp_server as srv

    @s.custom_route('/plan', methods=['GET', 'POST', 'OPTIONS'])
    async def plan(request):
        headers = chat.cors(request)
        if request.method == 'OPTIONS':
            return Response(status_code=204, headers=headers)
        uid = chat.verified_uid(request)
        if uid is None:
            return JSONResponse({'error': 'sign in again'}, status_code=401, headers=headers)
        sent = []
        if request.method == 'POST':
            try:
                sent = (await request.json())['transactions']
                assert isinstance(sent, list) and len(sent) <= MAX_SENT and all(isinstance(t, str) for t in sent)
            except Exception:
                return JSONResponse({'error': 'send {"transactions": [signed transaction, ...]}'}, status_code=400,
                                    headers=headers)

        def work():
            conn, checked = srv.store(), [decode(t) for t in sent]
            if None in checked:
                print('plan: a transaction failed the signature check', flush=True)
            for t in sorted((t for t in checked if t), key=lambda t: t.purchaseDate or 0):
                record(conn, uid, t)
            free = uid in chat.uncapped_uids() | free_uids()
            return status(conn, uid, datetime.now(timezone.utc), free)
        try:
            return JSONResponse(await anyio.to_thread.run_sync(work), headers=headers)
        except OtherAccount:
            return JSONResponse({'error': OTHER_ACCOUNT}, status_code=409, headers=headers)
