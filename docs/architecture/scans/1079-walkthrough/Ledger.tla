------------------------------- MODULE Ledger -------------------------------
(* The ledger import, checked for every batch of at most MaxLen transactions. *)
EXTENDS Integers, Sequences
CONSTANTS Ids, Amounts, MaxLen, DedupePerBatch
VARIABLES batch, once, twice

SmallAmounts == -1..1   \* A TLC configuration file can't hold a negative number.

Txn == [id : Ids, net : Amounts]
Batches == UNION {[1..n -> Txn] : n \in 0..MaxLen}
IdsOf(l) == {l[i].id : i \in 1..Len(l)}

\* With DedupePerBatch, an id is looked up in the ledger as it was before the batch.
RECURSIVE Import(_, _, _)
Import(l, seen, b) ==
  IF b = <<>> THEN l
  ELSE LET t  == Head(b)
           ok == t.net = 0 /\ t.id \notin seen
           l2 == IF ok THEN Append(l, t) ELSE l
       IN  Import(l2, IF DedupePerBatch THEN seen ELSE IdsOf(l2), Tail(b))

Init == /\ batch \in Batches
        /\ once  = Import(<<>>, {}, batch)
        /\ twice = Import(once, IdsOf(once), batch)
Next == UNCHANGED <<batch, once, twice>>

RECURSIVE Total(_)
Total(l) == IF l = <<>> THEN 0 ELSE Head(l).net + Total(Tail(l))

Balanced   == Total(once) = 0
Idempotent == twice = once
UniqueIds  == \A i, j \in 1..Len(once) : once[i].id = once[j].id => i = j
=============================================================================
