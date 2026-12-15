"""Compare two separate imports with a reference model on generated batches."""
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st


def model(ledger, batch):
    for txn_id, postings in batch:
        if sum(postings) == 0 and txn_id not in [i for i, _ in ledger]:
            ledger = ledger + [(txn_id, postings)]
    return ledger


def conforming(ledger, batch):
    seen = {i for i, _ in ledger}
    out = list(ledger)
    for txn_id, postings in batch:
        if sum(postings) == 0 and txn_id not in seen:
            seen.add(txn_id)
            out.append((txn_id, postings))
    return out


def divergent(ledger, batch):
    """Looks ids up once, before the batch, so a repeat inside the batch posts twice."""
    seen = {i for i, _ in ledger}
    return ledger + [(i, p) for i, p in batch if sum(p) == 0 and i not in seen]


amounts = st.integers(-5, 5)
postings = st.one_of(amounts.map(lambda a: [a, -a]), st.lists(amounts, max_size=3))
batches = st.lists(st.tuples(st.integers(0, 4), postings), max_size=6)


@pytest.mark.parametrize("production", [conforming, divergent])
@settings(max_examples=500, derandomize=True, database=None)
@given(first=batches, second=batches)
def test_import_matches_the_model(production, first, second):
    ledger = model([], first)
    assert production(ledger, second) == model(ledger, second)


@pytest.mark.parametrize("production", [conforming, divergent])
@settings(max_examples=500, derandomize=True, database=None)
@given(batch=batches)
def test_importing_twice_changes_nothing(production, batch):
    once = production([], batch)
    assert production(once, batch) == once
    assert sum(sum(p) for _, p in once) == 0
