# 2026-12-16: iPhone app toward the App Store (#279, PR #293)

## Done today (all on `feat/279-ios-core`, in PR #293, not merged)

- PR flags (#236) on iOS, rest countdown at the top, chat pull-down steps smaller before closing.
- Start workout button; no Finish at the top. Opening the app no longer starts the lock screen card or rest
  timer; Start (or checking a set) does. Finish is at the end of the workout.
- TestFlight: builds 1–4 uploaded. Internal group "Me" (all builds) with Thom as tester.
- App Store requirements:
  - **Chat open to every signed-in account** (Thom's call: "the chat needs to work for any user").
    `WILO_CHAT_OPEN=0` brings back the `WILO_CHAT_UIDS` invite list. Daily and spend caps still apply.
  - **Sign in with Apple** (guideline 4.8) next to Google, through Firebase.
  - **Delete account** (5.1.1(v)): `POST /account/delete` removes Postgres rows, B2 files under
    `users/{uid}/`, Firestore docs and the Firebase user. The owner's uid (config/wilo.json) is refused so Thom
    can't wipe his own history by mistake.
  - `fe/privacy.html`, `ios/AppStore/listing.md` (listing text, App Privacy answers, review notes) and
    `ios/AppStore/screenshots/` (demo mode, scaled to 6.9").

## Waiting on Thom

- Enable the **Apple** provider in Firebase Console > Authentication > Sign-in method (until then Sign in with
  Apple fails).
- A contact email for the privacy page (`CONTACT_EMAIL` placeholder in `fe/privacy.html`).
- OK to merge PR #293: Render deploys the server (open chat, delete endpoint) and Hosting the privacy page. The
  App Store review needs both live.
- Then fill App Store Connect from `listing.md` (most of it can go through the API key) and Submit for Review.

## Notes

- Uploads: the App Manager API key can't sign exports; export/upload uses the Xcode-signed-in account.
- The Pro Max simulator wouldn't render with two simulators running (memory); screenshots were taken on the
  iPhone 18 Pro and scaled (same aspect ratio within 0.1%).
- Sign in with Apple token revocation on delete isn't done (needs an Apple key in Firebase); Apple asks for it
  for apps using Sign in with Apple.
