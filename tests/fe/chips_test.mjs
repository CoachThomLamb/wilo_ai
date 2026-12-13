// #254: a tap runs the tool. Run with: node tests/fe/chips_test.mjs
// Extracts withChip and pick from fe/chat.js verbatim and checks which button saves, which asks Wilo, which sends.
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
const constant = name => eval(src.match(new RegExp(`const ${name} = (.+);`))[1])

const ASK = constant('ASK')
const YES = constant('YES')
const withChip = eval(`(${extract('withChip')})`)
const chip = { tool: 'change_workout', args: { doc_id: 'd', ops: [{ op: 'remove', exId: 'x3' }] }, say: 'Yes, save it' }

// Wilo's dry run with no buttons: one button, the chip's label, which saves.
let m = withChip({ role: 'coach', text: 'Drop calf raises?' }, { chip }, 'calves are fried')
assert.deepEqual(m.choices, ['Yes, save it'])
assert.equal(m.apply, 'Yes, save it')
assert.equal(m.asked, undefined, 'not the router: no Ask Wilo')

// Wilo's own Yes/No buttons: Yes saves, No goes to Wilo as a message.
m = withChip({ role: 'coach', text: 'Drop them?', choices: ['Yes', 'No'] }, { chip }, 'x')
assert.deepEqual([m.choices, m.apply], [['Yes', 'No'], 'Yes'])
m = withChip({ role: 'coach', text: 'Save it?', choices: ['Save it', 'Change something'] }, { chip }, 'x')
assert.equal(m.apply, 'Save it')
// Buttons that aren't a yes (Monday / Wednesday): no chip, the buttons send as before.
m = withChip({ role: 'coach', text: 'Which day?', choices: ['Monday', 'Wednesday'] }, { chip }, 'x')
assert.equal(m.chip, undefined)
assert.equal(m.apply, undefined)

// The router's answer: Yes saves, Ask Wilo sends the typed message on.
m = withChip({ role: 'coach', text: 'Drop calf raise?' }, { chip: { ...chip, say: 'Drop calf raise?' }, ask: true, turnId: 7 },
  'drop calf raise')
assert.deepEqual([m.choices, m.apply, m.asked, m.turnId], [['Yes', ASK], 'Yes', 'drop calf raise', 7])

// No chip: the message is untouched.
assert.deepEqual(withChip({ role: 'coach', text: 'hi' }, {}, 'x'), { role: 'coach', text: 'hi' })
assert.ok(YES.test('yes please') && YES.test('OK') && !YES.test('No') && !YES.test('Yesterday?'))

// pick: which action a tap takes.
let busy = false, saves = 0
const calls = []
const save = () => saves++
const closeChoices = () => {}
const run = fn => fn()
const tap = (msg, label) => calls.push(['tap', label])
const send = (text, opts) => calls.push(['send', text, opts])
const input = { value: '' }
const form = { requestSubmit: () => calls.push(['typed', input.value]) }
const pick = eval(`(${extract('pick')})`)

const routed = withChip({ role: 'coach', text: 'Drop calf raise?' }, { chip, ask: true, turnId: 7 }, 'drop calf raise')
pick(routed, 'Yes')
assert.deepEqual(calls.pop(), ['tap', 'Yes'])
pick(routed, ASK)
assert.deepEqual(calls, [], 'answered: a second tap does nothing')
const asking = withChip({ role: 'coach', text: 'Drop calf raise?' }, { chip, ask: true, turnId: 7 }, 'drop calf raise')
pick(asking, ASK)
assert.deepEqual(calls.pop(), ['send', 'drop calf raise', { ask: true, show: ASK, turnId: 7 }])
const offered = withChip({ role: 'coach', text: 'Drop them?', choices: ['Yes', 'No'] }, { chip }, 'x')
pick(offered, 'No')
assert.deepEqual(calls.pop(), ['typed', 'No'], 'No is an ordinary answer to Wilo')
assert.ok(saves >= 3)

console.log('chips_test: all assertions passed')
