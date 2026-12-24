# Wilo on the App Store: listing, privacy answers, review notes

What goes into App Store Connect (app id 6848195908) for version 1.0. Screenshots are in `screenshots/`
(1320 × 2868, the 6.9" size; App Store Connect scales them down for smaller iPhones). They were taken in the
simulator's demo mode (`-demo`), so they show made-up workouts.

## Listing (App Store tab, en-CA)

- **Name:** Wilo
- **Subtitle** (30 max): Workout tracker with a coach
- **Category:** Health & Fitness. Secondary: Sports.
- **Support URL:** https://hiwilo.com/support.html
- **Marketing URL:** https://hiwilo.com/landing.html
- **Privacy Policy URL:** https://hiwilo.com/privacy.html
- **Copyright:** 2026 Thom Lamb
- **Keywords** (100 max, commas, no spaces):
  `workout,gym,log,tracker,strength,lifting,coach,ai,training,sets,reps,personal record,rest timer`
- **Promotional text** (170 max):
  Tell Wilo how training went and your next workout builds on it. Check off sets, beat your records, and ask your
  coach anything mid-workout.

### Description

Stop guessing what you did last time. Wilo keeps your training in one place and has a coach who reads it.

TRACK EVERY SET
• Your workout for the day, ready when you open the app
• Check off sets as you go; change weight, reps or time with a tap
• Rest timer starts when you check a set, with a sound or a spoken alert when it's done; set the rest for each exercise
• Gym busy? Reorder, skip, replace or add exercises as you go
• Missed a day? Move the workout to another one
• Your workout on the Lock Screen: the next set, the rest countdown and quick changes without unlocking

KNOW WHEN YOU BEAT YOUR BEST
• Personal records flagged the moment you check the set
• A summary when you finish: sets, volume, time and any new records

A COACH THAT KNOWS YOUR HISTORY
• Ask Wilo to plan a workout, swap an exercise or go lighter today
• It sees what you've done before, so each plan builds on the last
• Tap-to-answer replies when you're between sets

HANDS-FREE
• "Hey Siri, what's next in Wilo" and "Hey Siri, log my set"

WILO SUBSCRIPTION
• One week free, then a monthly subscription, which pays for your coach. The price is shown before you subscribe
• Renews every month until you cancel, at least a day before it renews, in Settings > your name > Subscriptions
• Terms: https://www.apple.com/legal/internet-services/itunes/dev/stdeula/
• Privacy: https://hiwilo.com/privacy.html

YOUR DATA
• Sign in with Apple or Google
• Delete your account and all your data from the app at any time

## App Privacy (App Store Connect > App Privacy)

Data collection: **Yes**. Tracking: **No** for every type. None of it is used for ads or shared with data brokers.

| Data type | Linked to the user | Used for |
|---|---|---|
| Contact Info: Name | Yes | App Functionality |
| Contact Info: Email Address | Yes | App Functionality |
| Health & Fitness: Fitness | Yes | App Functionality |
| User Content: Other User Content (chat messages, notes) | Yes | App Functionality |
| User Content: Photos or Videos (exercise videos you attach) | Yes | App Functionality |
| Identifiers: User ID | Yes | App Functionality |
| Purchases: Purchase History (the subscription) | Yes | App Functionality |

Not collected: location, contacts, browsing history, diagnostics, usage data, financial info,
sensitive info, Apple Health data.

## Age rating

All "None" except: none apply. Unrestricted web access: No. Gambling: No. Medical/treatment information: No
(Wilo plans workouts; it doesn't diagnose or treat). Result should be 4+; it's fine to set 12+ if Apple asks
because of the AI chat.

## App Review notes

> Wilo is a workout tracker with an AI coach (the chat uses Anthropic's Claude API). Sign in with Apple to
> create an account; no demo account is needed. Wilo then offers its subscription, with a free week (sandbox); start it to
> go on. A new account starts with no workouts, so the chat opens by itself.
> The first time, it says chat messages go to Anthropic and asks before sending anything: tap "OK, chat with Wilo".
> Then type "plan a workout for today". The coach may ask a question or two first, then puts the workout on the
> screen. Tap Start workout and check sets, and the rest timer and Lock Screen card appear. Account deletion: profile
> icon (top right) > Delete account.

## AI disclosure (guideline 5.1.2(i))

Before the first chat message, the chat shows "Wilo's coach is an AI": messages and the workouts it reads go to
Anthropic, with a link to the privacy policy and an "OK, chat with Wilo" button. Nothing goes to the AI until it's
tapped (from build 14; submit 15, which also stops sets being lost). The privacy policy names Anthropic too.
`ios/Wilo/PrivacyInfo.xcprivacy` lists the same data types as the App Privacy table above.

## Subscription (App Store Connect > Subscriptions, #280)

- **Before anything sells:** the Paid Apps agreement with bank and tax info; then apply to the Small Business Program (15%).
- **Group:** Wilo. **Product ID:** `com.hiwilo.wilo.monthly` (the app and `wilo/plans.py` look for exactly this). 1 month.
- **Price:** US$3.77 isn't one of Apple's price points if its steps still end in 9; take the nearest, 3.79.
- **Introductory offer:** free, 1 week, new subscribers, every country.
- **Name:** Wilo Monthly. **Description:** Your workouts and your coach. Plus a screenshot of the subscription screen.
- Attach it to version 1.0 on the version page ("In-App Purchases and Subscriptions"): a first one is reviewed with the app.
- **Turn it on:** `WILO_PAYWALL=1` on Render, before submitting, so the reviewer sees it. Friends who never pay: `WILO_FREE_UIDS`.

## Export compliance

`ITSAppUsesNonExemptEncryption = NO` is in `Wilo-Info.plist` (HTTPS only), so App Store Connect doesn't ask.
