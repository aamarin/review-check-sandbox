/-! Importing a batch twice changes nothing, and an import keeps the ledger's total. -/
namespace Ledger

structure Txn where
  id : Nat
  postings : List Int

def total : List Txn → Int
  | [] => 0
  | t :: l => t.postings.sum + total l

def accepts (l : List Txn) (t : Txn) : Prop := t.postings.sum = 0 ∧ t.id ∉ l.map Txn.id

instance (l : List Txn) (t : Txn) : Decidable (accepts l t) := by unfold accepts; infer_instance

def importOne (l : List Txn) (t : Txn) : List Txn := if accepts l t then t :: l else l

def importAll (l ts : List Txn) : List Txn := ts.foldl importOne l

theorem total_one (l : List Txn) (t : Txn) : total (importOne l t) = total l := by
  unfold importOne
  split
  · rename_i h; simp [total, h.1]
  · rfl

/-- The total is conserved, for every ledger and every batch. -/
theorem total_all (ts l : List Txn) : total (importAll l ts) = total l := by
  induction ts generalizing l with
  | nil => rfl
  | cons t ts ih =>
    show total (importAll (importOne l t) ts) = total l
    rw [ih, total_one]

/-- No transaction posts twice, for every batch imported into a ledger with unique ids. -/
theorem unique_ids (ts : List Txn) : ∀ l : List Txn, (l.map Txn.id).Nodup →
    ((importAll l ts).map Txn.id).Nodup := by
  induction ts with
  | nil => intro l h; exact h
  | cons t ts ih =>
    intro l h
    apply ih
    unfold importOne
    split
    · rename_i ha; exact List.nodup_cons.mpr ⟨ha.2, h⟩
    · exact h

theorem refused_after (l : List Txn) (t : Txn) : ¬ accepts (importOne l t) t := by
  unfold importOne
  split
  · simp [accepts]
  · assumption

theorem refused_one {l : List Txn} {t : Txn} (u : Txn) (h : ¬ accepts l t) :
    ¬ accepts (importOne l u) t := by
  unfold importOne
  split
  · intro ha
    apply h
    refine ⟨ha.1, fun hm => ha.2 ?_⟩
    simp only [List.map_cons, List.mem_cons]
    exact Or.inr hm
  · exact h

theorem refused_all (ts : List Txn) {l : List Txn} {t : Txn} (h : ¬ accepts l t) :
    ¬ accepts (importAll l ts) t := by
  induction ts generalizing l with
  | nil => exact h
  | cons u ts ih => exact ih (refused_one u h)

theorem all_refused (ts l : List Txn) : ∀ t ∈ ts, ¬ accepts (importAll l ts) t := by
  induction ts generalizing l with
  | nil => intro t ht; cases ht
  | cons u ts ih =>
    intro t ht
    cases ht with
    | head => exact refused_all ts (refused_after l u)
    | tail _ h => exact ih (importOne l u) t h

theorem import_refused (ts l : List Txn) (h : ∀ t ∈ ts, ¬ accepts l t) : importAll l ts = l := by
  induction ts with
  | nil => rfl
  | cons u ts ih =>
    have hu : importOne l u = l := by simp [importOne, h u (List.mem_cons_self ..)]
    show importAll (importOne l u) ts = l
    rw [hu]
    exact ih fun t ht => h t (List.mem_cons_of_mem _ ht)

/-- A second import of the same batch changes nothing, for every ledger and every batch. -/
theorem import_twice (l ts : List Txn) : importAll (importAll l ts) ts = importAll l ts :=
  import_refused ts _ (all_refused ts l)

end Ledger
#print axioms Ledger.total_all
#print axioms Ledger.import_twice
#print axioms Ledger.unique_ids
