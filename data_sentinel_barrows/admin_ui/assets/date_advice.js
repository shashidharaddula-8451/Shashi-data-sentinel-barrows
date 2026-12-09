/* Keep late warehouse results from replacing a user's date selection. */
(function () {
    function apply(advice, selected, table, catalog, schema, previous) {
        const noUpdate = window.dash_clientside.no_update;
        const fqn = [catalog, schema, table].join(".");
        const triggered = window.dash_clientside.callback_context.triggered || [];
        const valueChanged = triggered.some(item => item.prop_id === "ob-date-col.value");
        let state = Object.assign({}, previous || {});
        const hadFqn = typeof state.fqn === "string" && state.fqn.length > 0;
        const tableChanged = hadFqn && state.fqn !== fqn;
        if (!hadFqn) {
            state = {fqn: fqn, userChanged: false, applied: selected};
        } else if (tableChanged) {
            state = {fqn: fqn, userChanged: false, applied: selected};
        }
        if (valueChanged && !tableChanged && selected !== null && selected !== undefined
                && selected !== state.applied) {
            state.userChanged = true;
            state.applied = selected;
        }
        if (!advice || advice.fqn !== fqn) {
            if (tableChanged) {
                state.applied = null;
                state.optionsHash = null;
                state.appliedRequestId = null;
            }
            return tableChanged ? [[], null, state] : [noUpdate, noUpdate, state];
        }
        if (advice.pending) {
            return [noUpdate, noUpdate, state];
        }
        state.requestId = advice.request_id;
        if (state.appliedRequestId === advice.request_id) {
            return [noUpdate, noUpdate, state];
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
        return [optionsUpdate, value, state];
    }
    window.dash_clientside = Object.assign({}, window.dash_clientside, {
        dateAdvice: {apply: apply}
    });
})();
