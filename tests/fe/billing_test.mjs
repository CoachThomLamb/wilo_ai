// #248: "coaching left this week", the pay card and Manage billing in the coach chat. Run with:
// node tests/fe/billing_test.mjs
// Extracts setPlan and closed from fe/chat.js verbatim and runs them on a tiny fake DOM.
import { readFileSync } from 'node:fs'
import assert from 'node:assert/strict'

const src = readFileSync(new URL('../../fe/chat.js', import.meta.url), 'utf8')
function extract(name) {
  const start = src.indexOf(`function ${name}(`)
  assert.notEqual(start, -1, `${name} not found`)
  let depth = 0
  for (let j = src.indexOf('{', start); j < src.length; j++) {
    if (src[j] === '{') depth++
    else if (src[j] === '}' && --depth === 0) return src.slice(start, j + 1)
  }
  throw new Error(`${name} not closed`)
}

class El {
  constructor(tag) { this.tag = tag; this.children = []; this.className = ''; this.textContent = ''; this.hidden = false
    this.style = {}; this.handlers = {}; this.disabled = false }
  append(...els) { this.children.push(...els) }
  replaceChildren(...els) { this.children = els }
  remove() { log.children = log.children.filter(c => c !== this) }
  addEventListener(ev, fn) { this.handlers[ev] = fn }
  querySelectorAll(sel) {   // ".a, .b.c": direct children with all of one alternative's classes
    const alts = sel.split(',').map(s => s.trim().split('.').filter(Boolean))
    return this.children.filter(el => typeof el === 'object' && alts.some(cs => cs.every(c => el.className.split(' ').includes(c))))
  }
}
const document = { createElement: tag => new El(tag) }
const log = new El('div')
const meter = new El('div')
const billingBtn = new El('button')
function bubble(role, text) { const el = new El('div'); el.className = 'msg ' + role; el.textContent = text; log.append(el); return el }
const checkouts = []
const checkout = btn => checkouts.push(btn)
const manage = () => {}
let plan = null

const setPlan = eval(`(${extract('setPlan')})`)
const closed = eval(`(${extract('closed')})`)

// Billing off / unknown: nothing shows.
setPlan(null)
assert.equal(meter.hidden, true)
assert.equal(billingBtn.hidden, true)
setPlan({ billing: false, state: 'open', open: true, left: null })
assert.equal(meter.hidden, true)
setPlan({ state: 'waitlist', open: false })
assert.equal(plan, null, 'the waitlist is chat.js\'s other message, not a plan')

// Free week: a bar at the share left, days left, no Manage billing (no Stripe account yet).
setPlan({ billing: true, state: 'trial', open: true, left: 0.62, trialDaysLeft: 3, canManage: false })
assert.equal(meter.hidden, false)
assert.equal(meter.children[0], 'Coaching left this week · free week: 3 days left')
assert.equal(meter.children[1].children[0].style.width, '62%')
assert.equal(billingBtn.hidden, true)
assert.ok(!JSON.stringify(meter.children).includes('$'), 'never dollars')

// Paying, card failed: Manage billing in the menu and an "Update your card" link.
setPlan({ billing: true, state: 'paid', open: true, left: 1, canManage: true, pastDue: true })
assert.equal(billingBtn.hidden, false)
assert.equal(meter.children.at(-1).textContent, 'Update your card')

// Paused with a pay card: title, body, button that goes to checkout.
const pay = { reason: 'trial_ended', title: 'Your free week is up', body: 'You logged 3 workouts with Wilo this week. Keep going for $10/mo.', button: 'Keep going' }
closed({ open: false, pay, message: 'x' })
const card = log.children.at(-1)
assert.equal(card.className, 'pay')
assert.deepEqual(card.children.slice(0, 3).map(c => c.textContent), [pay.title, pay.body, 'Keep going'])
card.children[2].handlers.click()
assert.equal(checkouts.length, 1)
closed({ open: false, pay, message: 'x' })
assert.equal(log.querySelectorAll('.pay').length, 1, 'shown once, not stacked')

// Paused with no card to ask for (paying, or billing off): the server's words.
log.children = []
closed({ open: false, pay: null, message: "You've used this week's coaching. Wilo is back Monday." })
assert.equal(log.children.length, 1)
assert.equal(log.children[0].className, 'msg coach paused')
assert.match(log.children[0].textContent, /back Monday/)

console.log('billing_test: all assertions passed')
