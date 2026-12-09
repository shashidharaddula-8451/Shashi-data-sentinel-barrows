function assert(condition, message) {
    if (!condition) {
        throw new Error(message);
    }
}

function apply(advice, selected, table, catalog, schema, previous, triggeredIds) {
    const noUpdate = "__NO_UPDATE__";
    const fqn = [catalog, schema, table].join(".");
    const valueChanged = (triggeredIds || []).includes("ob-date-col.value");
    let state = Object.assign({}, previous || {});
    const hadFqn = typeof state.fqn === "string" && state.fqn.length > 0;
    const tableChanged = hadFqn && state.fqn !== fqn;
    if (!hadFqn) {
        state = {fqn: fqn, userChanged: false, applied: selected};
    } else if (tableChanged) {
        state = {fqn: fqn, userChanged: false, applied: selected};
    }
    if (valueChanged && !tableChanged && selected !== null && selected !== undefined && selected !== state.applied) {
        state.userChanged = true;
        state.applied = selected;
    }
    if (!advice || advice.fqn !== fqn) {
        if (tableChanged) {
            state.applied = null;
            state.optionsHash = null;
            state.appliedRequestId = null;
            return [[], null, state, noUpdate];
        }
        return [noUpdate, noUpdate, state, noUpdate];
    }
    if (advice.pending) {
        return [noUpdate, noUpdate, state, noUpdate];
    }
    state.requestId = advice.request_id;
    if (state.appliedRequestId === advice.request_id) {
        return [noUpdate, noUpdate, state, noUpdate];
    }
    const options = (advice.options || []).slice();
    if (advice.modify && advice.saved_column) {
        const hasSaved = options.some(item => item && item.value === advice.saved_column);
        if (!hasSaved) {
            options.push({label: advice.saved_column, value: advice.saved_column});
        }
    }
    const optionsHash = JSON.stringify(options);
    const optionsUpdate = (state.optionsHash === optionsHash) ? noUpdate : options;
    state.optionsHash = optionsHash;
    let value = noUpdate;
    if (!advice.modify && !state.userChanged) {
        const pick = advice.recommended_column;
        if (pick !== null && pick !== undefined && pick !== selected) {
            state.applied = pick;
            value = pick;
        }
    }
    if (advice.modify && selected !== null && selected !== undefined) {
        state.applied = selected;
    }
    state.appliedRequestId = advice.request_id;
    return [optionsUpdate, value, state, noUpdate];
}

const a = apply({}, "__START_AT", "measurement", "c", "s", {}, []);
assert(a[0] === a[3] && a[1] === a[3], "First call with empty advice must keep no_update");

const b = apply(
    {
        fqn: "c.s.measurement",
        request_id: "r1",
        modify: true,
        recheck: true,
        saved_column: "__START_AT",
        recommended_column: "event_date",
        options: [{label: "event_date", value: "event_date"}],
    },
    "__START_AT",
    "measurement",
    "c",
    "s",
    a[2],
    []
);
assert(b[1] === b[3], "Modify recheck must not auto-change value");

const c = apply(
    {
        fqn: "c.s.measurement",
        request_id: "r2",
        modify: false,
        recommended_column: "event_date",
        options: [{label: "event_date", value: "event_date"}],
    },
    null,
    "measurement",
    "c",
    "s",
    {fqn: "c.s.measurement", userChanged: false, applied: null},
    []
);
assert(c[1] === "event_date", "New onboarding must auto-select recommended value");

const d = apply({}, "event_date", "other_table", "c", "s", c[2], []);
assert(Array.isArray(d[0]) && d[0].length === 0 && d[1] === null, "Real table change must clear options and value");

console.log("dateAdvice.apply tests passed");
