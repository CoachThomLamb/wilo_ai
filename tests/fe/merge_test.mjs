// The tracker's merge of a new coach plan into the log (#126, #145): logged sets, renames,
// deletions and added exercises survive. Run with: node tests/fe/merge_test.mjs. The cases are in
// tests/fixtures/merge_plan.json, shared with the iPhone app (#279).
// Extracts makeExercise and mergePlan from fe/index.html verbatim.
import { readFileSync } from 'node:fs'
import assert from 'node:assert/strict'

const html = readFileSync(new URL('../../fe/index.html', import.meta.url), 'utf8')
function extract(name) {
  const start = html.indexOf(`function ${name}(`)
  assert.notEqual(start, -1, `${name} not found`)
  let depth = 0
  for (let j = html.indexOf('{', start); j < html.length; j++) {
    if (html[j] === '{') depth++
    else if (html[j] === '}' && --depth === 0) return html.slice(start, j + 1)
  }
  throw new Error(`${name} not closed`)
}
let n = 0
const uid = () => 'ex' + (n++)
const userExId = () => 'u-' + (n++)
const makeExercise = eval(`(${extract('makeExercise')})`)
const mergePlan = eval(`(${extract('mergePlan')})`)

const def = (exId, name, sets = 3, extra = {}) => ({ exId, name, sets, ...extra })
const view = ex => ex.map(x => `${x.exId}:${x.name}:${x.sets.filter(s => s.done).length}/${x.sets.length}${x.removed ? ':removed' : ''}`)

// The cases the iPhone app's port runs too (#279): tests/fixtures/merge_plan.json.
const { cases } = JSON.parse(readFileSync(new URL('../fixtures/merge_plan.json', import.meta.url), 'utf8'))
for (const c of cases) {
  const current = c.current.map(makeExercise)
  const m = mergePlan(current, c.plan, c.prevPlan)
  assert.deepEqual(view(m), c.expect, c.name)
  const by = exId => m.find(x => x.exId === exId)
  for (const [exId, sets] of Object.entries(c.sets || {}))
    assert.deepEqual(by(exId).sets.map(s => [s.lbs, s.reps, s.done]), sets, c.name)
  for (const [exId, media] of Object.entries(c.media || {})) assert.deepEqual(by(exId).media, media, c.name)
  for (const [exId, fields] of Object.entries(c.fields || {}))
    for (const [k, v] of Object.entries(fields)) assert.equal(by(exId)[k], v, c.name)
  // A matched exercise keeps its instanceId (the web's own bookkeeping; the app keys by exId only).
  for (const x of m) { const old = current.find(o => o.exId === x.exId); if (old) assert.equal(x.instanceId, old.instanceId, c.name) }
}
console.log(`merge_test: ${cases.length} fixture cases passed`)

// Sets checked elsewhere (the iPhone Shortcut, #276) come in; a set unchecked here, or this phone's own echo, doesn't.
{
  const mergeChecks = eval(`(${extract('mergeChecks')})`)
  const ex = [def('x1', 'Bench'), def('x2', 'Row')].map(makeExercise)
  ex[0].sets[1].lbs = 225   // typed here, not saved yet
  const saved = (doneSets) => [{ exId: 'x1', sets: [0, 1, 2].map(i => ({ done: doneSets.includes(i) })) }]
  assert.equal(mergeChecks(ex, saved([1]), saved([])), 1)
  assert.equal(ex[0].sets[1].done, true)
  assert.equal(ex[0].sets[1].lbs, 225, 'typed numbers stay')
  ex[0].sets[1].done = false   // unchecked here: a later snapshot that still has it done doesn't re-check it
  assert.equal(mergeChecks(ex, saved([1]), saved([1])), 0)
  assert.equal(mergeChecks(ex, saved([0]), saved([]), saved([0])), 0, "this phone's own save echoing back")
  assert.equal(mergeChecks(ex, saved([2]), undefined), 1, 'no log before')
}
console.log('mergeChecks ok')
