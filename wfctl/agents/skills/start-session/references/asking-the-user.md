# Asking the user

Read this before you ask the user a question. It covers how to explain a decision and
how to wait for the answer. The accepted records and the step or skill you're
following already say when to ask, stop, or go on, and this file doesn't change that.

## Check whose decision it is

1. If the accepted requirements and records settle the question, decide it yourself. The
   same goes for a routine choice or correction that stays within the accepted
   requirements, the architectural decisions, and what you're already authorized to do.
   A correction that changes no requirement still has to meet the other two. Report it
   as your decision, and keep working.
2. If an existing rule reserves the decision for the user, it's theirs. So is a
   business rule that no source states, a material risk that no record covers, a change
   to an accepted decision, and an exception to a required check. Strong evidence
   belongs in your recommendation. It doesn't make the decision yours.
3. If you can't tell, check the requirements and accepted records that apply before you
   ask anyone. If they don't settle it, treat the decision as the user's, and say what
   you're unsure about.

For a review finding or a change in scope,
`.agents/skills/resolving-engineering-findings/SKILL.md` says who decides.

## Explain the decision

Write for someone who hasn't read the code or your last few messages. Cover these, in
this order:

1. What happens now, who it affects, why it matters, and what can't go ahead until
   it's answered. If nothing in the current work depends on the answer, don't ask for it
   now. Say which issue will settle it, and record the question there by following
   `.agents/skills/writing-an-issue/SKILL.md`, which checks whether it's a security
   finding. Never put off a decision that affects the current work's security
   requirements, acceptance criteria, or architectural decisions.
2. The realistic alternatives, and what each one would mean for the people affected.
   Leave out an option nobody would choose.
3. What you recommend, and why. Recommend the smallest action that is enough. If the
   evidence doesn't favor an option, say that instead.
4. The risk that stays open, what you don't know, and the cost of more work when it
   affects the choice.
5. The decision, as a question ending in a question mark. Each question asks for one
   decision.

These aren't headings to fill in. Two sentences can be enough.

Each approval needs its own answer. You can present independent requests in one message,
but write each as a separate question, and don't read a yes to one as a yes to another.
For example, permission to push a branch isn't permission to open the PR.

Leave out how the code works unless it changes the decision. If the user asks for that
detail, give it without asking the question again. A request for detail isn't an
answer, so the question stays open.

For example:

> An export that fails partway leaves a file that looks complete, so someone could send
> a customer half their data. We could delete the partial file, or keep it and mark it
> as incomplete. I recommend deleting it, since a marked file can still be sent by
> mistake. The user would have to run the export again. Should a failed export delete
> its file?

## While you wait

Show the question once in each session. If a new session starts while the question is
still open, such as after a restart, show it once there too. If a hook tells you to
continue while you're waiting, reply in one line without repeating the question. Silence
isn't an answer, and it approves nothing.

## When you aren't asking for a decision

Make it clear that the user doesn't have to decide anything. A recommendation says what
you'll do. A progress update or a completion report says where the work stands and
what's still open. A warning says what could go wrong, and whether the user needs to
act. A comprehension question, such as one from `/plan-walkthrough`, checks what the
user understands, so it carries no recommendation.
