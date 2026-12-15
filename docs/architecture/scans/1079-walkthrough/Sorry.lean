/-! A person signs off on one revision. Work may start only on that revision. -/
namespace Approval

structure State where
  rev : Nat := 1
  signed : Option Nat := none
  started : Option Nat := none

inductive Step (gate : State → Prop) : State → State → Prop
  | edit  {s} : s.started = none → Step gate s { s with rev := s.rev + 1 }
  | sign  {s} : s.started = none → Step gate s { s with signed := some s.rev }
  | start {s} : s.started = none → gate s → Step gate s { s with started := some s.rev }

inductive Reach (gate : State → Prop) : State → Prop
  | init : Reach gate {}
  | step {s t} : Reach gate s → Step gate s t → Reach gate t

def Safe (s : State) : Prop := ∀ r, s.started = some r → s.signed = some r

def bound (s : State) : Prop := s.signed = some s.rev
def any   (s : State) : Prop := s.signed ≠ none

/-- False, but left unproved. Lean prints a warning and exits 0. -/
theorem any_safe {s : State} (h : Reach any s) : Safe s := by
  sorry

end Approval
#print axioms Approval.any_safe
