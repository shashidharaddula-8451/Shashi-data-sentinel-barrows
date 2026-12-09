const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
global.window = {dash_clientside: {no_update: "NO_UPDATE", callback_context: {triggered: []}}};
require(path.join(__dirname, "../assets/date_advice.js"));
const apply = window.dash_clientside.dateAdvice.apply;
const initial = {
    fqn: "dev.config.events", request_id: "one", recommended_column: "event_date",
    options: [{value: "event_date"}, {value: "updated"}]
};
function run(advice, value, state, trigger) {
    window.dash_clientside.callback_context.triggered = [{prop_id: trigger}];
    return apply(advice, value, "events", "dev", "config", state);
}
let result = run(initial, null, {}, "ob-date-col-advice.data");
assert.equal(result[1], "event_date");
let state = result[2];
result = run(initial, "updated", state, "ob-date-col.value");
assert.equal(result[1], "NO_UPDATE");
state = result[2];
assert.equal(state.userChanged, true);
result = run({...initial, recommended_column: "other"}, "updated", state, "ob-date-col-advice.data");
assert.equal(result[1], "NO_UPDATE");
// Changing back to the automatic value is still a user decision.
result = run(initial, "event_date", state, "ob-date-col.value");
result = run({...initial, recommended_column: "other"}, "event_date", result[2], "ob-date-col-advice.data");
assert.equal(result[1], "NO_UPDATE");
// A response for the old table cannot alter options or the current selection.
result = run({...initial, fqn: "dev.config.old"}, "updated", state, "ob-date-col-advice.data");
assert.deepEqual(result.slice(0, 2), ["NO_UPDATE", "NO_UPDATE"]);
// Untouched selections follow the completed profile.
result = run({...initial, recommended_column: "updated"}, "event_date",
    {fqn: initial.fqn, requestId: "one", applied: "event_date", userChanged: false}, "ob-date-col-advice.data");
assert.equal(result[1], "updated");
// Same request id should not re-apply options/value.
result = run({...initial, recommended_column: "other"}, "updated", result[2], "ob-date-col-advice.data");
assert.equal(result[1], "NO_UPDATE");
// A new request id can apply once again.
result = run({...initial, request_id: "two", recommended_column: "other"}, "updated", result[2], "ob-date-col-advice.data");
assert.equal(result[1], "other");
result = run({...initial, modify: true, saved_column: "saved"}, "saved", {}, "ob-date-col-advice.data");
assert.equal(result[1], "saved");
result = run({...initial, modify: true, saved_column: "saved", recheck: true}, "saved",
    result[2], "ob-date-col-advice.data");
assert.equal(result[1], "event_date");
result = run({}, null, {}, "ob-table.value");
result = run({}, "updated", result[2], "ob-date-col.value");
result = run(initial, "updated", result[2], "ob-date-col-advice.data");
assert.equal(result[1], "NO_UPDATE");
console.log("PASS: user edits, edits back, edits before the first result, stale tables, untouched picks, modify mode, and Check again");
