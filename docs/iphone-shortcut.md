# Log your next set from an iPhone Shortcut

Check off today's next set without opening Wilo: from a home-screen widget, Siri ("Hey Siri, next set"), or the
Action Button. The Shortcut checks the first set you haven't done, with the numbers the tracker has for it, and
tells you what's next. To change the weight or reps, use the tracker. (#276)

## 1. Get your key

In Wilo, ⋯ menu → **iPhone shortcut key** → **Copy**. It's shown once. Making a new key stops the old one.
Treat it like a password: anyone with it can check off your sets.

## 2. Build the Shortcut

Open the **Shortcuts** app → **+** → name it "Next set". Add these actions:

1. **Get Contents of URL**
   - URL: `https://wilo-connector.onrender.com/shortcut/next-set`
   - Tap **Show More**: Method **POST**
   - Headers → Add new header: key `Authorization`, value `Bearer ` followed by your key (one space after Bearer)
2. **Get Dictionary Value**: get **Value** for key `text` in **Contents of URL**
3. **Show Result** (or **Speak Text**, for Siri and the Action Button) with **Dictionary Value**

Run it once to check: it says something like "✓ Squat 225×5 (set 2/5). Next: Squat 225×5".

Want to see what's next without checking anything? Make a second Shortcut with Method **GET**.

## 3. Put it where you'll use it

- **Home screen widget:** long-press the home screen → **Edit** → **Add Widget** → **Shortcuts** → pick "Next set".
- **Siri:** say the Shortcut's name ("Hey Siri, next set").
- **Action Button** (iPhone 15 Pro and later): Settings → Action Button → **Shortcut** → "Next set".
- **Lock screen:** add the Shortcuts widget there too.

## What it says

- "✓ ... Next: ..." — checked; here's the next one
- "That was the last set: finish the workout in Wilo" — finishing (and the rating) stays in the tracker
- "Workout done: every set is checked" / "No workout today"
- "Sign in again: make a new shortcut key in Wilo's ⋯ menu" — the key is wrong or was replaced

The server sleeps when nobody's used it for 15 minutes, so the first run can take about a minute.
