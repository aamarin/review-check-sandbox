------------------------------ MODULE Approval ------------------------------
(* A person signs off on one revision. Work may start only on that revision. *)
EXTENDS Naturals
CONSTANTS MaxRev, Gate      \* Gate is "bound", "any" or "never"
VARIABLES rev, signed, started
vars == <<rev, signed, started>>
None == 0

Init == rev = 1 /\ signed = None /\ started = None

Allowed == CASE Gate = "bound" -> signed = rev
             [] Gate = "any"   -> signed # None
             [] Gate = "never" -> FALSE

Edit  == started = None /\ rev < MaxRev /\ rev' = rev + 1 /\ UNCHANGED <<signed, started>>
Sign  == started = None /\ signed' = rev /\ UNCHANGED <<rev, started>>
Start == started = None /\ Allowed /\ started' = rev /\ UNCHANGED <<rev, signed>>

Next == Edit \/ Sign \/ Start
Spec == Init /\ [][Next]_vars

Safe == started # None => signed = started
\* Expected to fail. A violation shows that work can start.
NeverStarts == started = None
=============================================================================
