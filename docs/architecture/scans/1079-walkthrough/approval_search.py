"""Exhaustive search of the approval rule in plain Python, to the same bound as TLC."""
import sys
from collections import deque

GATES = {
    "bound": lambda rev, signed: signed == rev,
    "any": lambda rev, signed: signed is not None,
}


def search(gate, max_rev=5):
    start = (1, None, None)
    paths, queue = {start: []}, deque([start])
    while queue:
        state = queue.popleft()
        rev, signed, started = state
        if started is not None and signed != started:
            return len(paths), paths[state]
        if started is not None:
            continue
        steps = [("sign", (rev, rev, None))]
        if rev < max_rev:
            steps.append(("edit", (rev + 1, signed, None)))
        if GATES[gate](rev, signed):
            steps.append(("start", (rev, signed, rev)))
        for name, nxt in steps:
            if nxt not in paths:
                paths[nxt] = paths[state] + [name]
                queue.append(nxt)
    return len(paths), None


states, trace = search(sys.argv[1])
print(f"{states} states;", "holds" if trace is None else "violated: " + " -> ".join(trace))
sys.exit(trace is not None)
