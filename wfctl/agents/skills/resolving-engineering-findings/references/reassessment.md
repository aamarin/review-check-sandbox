# Reassessing after a second correction

The count for this rule reached two (`SKILL.md` step 4), and it needs a third
correction.
Patching case by case isn't converging, so look at the approach before you
change the code again.

## Write these five

1. The intended outcome and the decisions that bind it: what the rule is for,
   and the records or requirements it has to satisfy.
2. The failure mechanism, or what remains uncertain: why cases keep turning
   up. Reproduce the failure before you explain it.
3. The earlier corrections and the assumptions they made. Read each commit
   `wfctl corrections` lists (`SKILL.md` step 4), name the assumption the
   earlier fixes shared, and run one check whose result would differ if it
   were false. If that check can't tell the explanations apart, say so under
   item 2.
4. The alternatives and why you chose one, including keeping the approach.
5. The verification obligations the choice affects, and the tests that change.

Two questions help with items 3 and 4:

1. **Which component should own the rule?** The fixes might keep failing because
   this component can't see what it needs, or because another one already
   enforces the rule.
2. **Does the outcome need all of the evaluation?** Check whether the
   evaluation is larger than the outcome needs, such as a test matrix that
   covers setups no criterion names.

## Choose one

- **Continue.** The approach is right and the cases were gaps in it. Say why
  the next fix closes the class and not just the case.
- **Redesign.** The approach can't cover the class. A redesign that moves a
  boundary, changes an accepted record, or changes a control's threat model
  goes through `design-levels` and the records route before any fix commit.
- **Escalate.** The maintainer decides. A security risk, or a material finding
  you can't fix on this branch, escalates.

A reassessment never accepts a risk. It chooses an approach, and what stays
unfixed stays open.

## Record it

Put the five answers and the choice in the body of the commit that carries it
out, with `Reassessed: <rule>` and `Corrects: <rule>` trailers. A commit is
public, so leave an unfixed security case out of that body (`SKILL.md` step
6). If you escalate and commit nothing, report it as `SKILL.md` step 8 says.
