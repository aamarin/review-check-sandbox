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

/-- Holds for every number of revisions and every history, with no bound. -/
theorem bound_safe {s : State} (h : Reach bound s) : Safe s := by
  cases h with
  | init => intro r hr; simp at hr
  | step _ st =>
    cases st with
    | edit hn => intro r hr; simp [hn] at hr
    | sign hn => intro r hr; simp [hn] at hr
    | start hn hg =>
      intro r hr
      simp at hr
      subst hr
      exact hg

/-- The author has to supply the counterexample: sign, edit, start. -/
theorem any_unsafe : ∃ s, Reach any s ∧ ¬ Safe s := by
  refine ⟨{ rev := 2, signed := some 1, started := some 2 }, ?_, ?_⟩
  · exact .step (.step (.step .init (.sign rfl)) (.edit rfl)) (.start rfl (by simp [any]))
  · intro h; have := h 2 rfl; simp at this

/-- Work can start under `bound`, so `bound_safe` isn't true only because nothing happens. -/
theorem bound_starts : ∃ s, Reach bound s ∧ s.started = some 1 :=
  ⟨_, .step (.step .init (.sign rfl)) (.start rfl rfl), rfl⟩

def never (_ : State) : Prop := False

/-- Also proved, though this gate never lets work start. Lean gives no warning. -/
theorem never_safe {s : State} (h : Reach never s) : Safe s := by
  cases h with
  | init => intro r hr; simp at hr
  | step _ st =>
    cases st with
    | edit hn => intro r hr; simp [hn] at hr
    | sign hn => intro r hr; simp [hn] at hr
    | start _ hg => exact hg.elim

end Approval
#print axioms Approval.bound_safe
#print axioms Approval.any_unsafe
#print axioms Approval.bound_starts
#print axioms Approval.never_safe
