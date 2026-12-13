# Sources

The method is wfctl's own text. These are what it was built from. Version 1.2.
The comparison and the replay results are in wfctl's
`docs/architecture/scans/1167-evaluation.md`.

| Part | Source |
| --- | --- |
| Stop patching and reassess | [obra/superpowers `systematic-debugging`](https://github.com/obra/superpowers/blob/522986dabe61efd8bee711a6ffe30df679cf6195/skills/systematic-debugging/SKILL.md), which stops at three failed fixes. wfctl's maintainer set the threshold at two. |
| Verify first, clarify unclear items, push back with evidence | [obra/superpowers, the feedback reception skill](https://github.com/obra/superpowers/blob/3fb75974186ea7fada621d8ab77b3b02169baf57/skills/receiving-code-review/SKILL.md) (MIT, © 2025 Jesse Vincent) |
| Materiality, approving a change that improves code health without requiring perfection, optional suggestions, facts over preference, clarifying code a reviewer misread | [Google engineering practices](https://github.com/google/eng-practices/tree/deaff2f9ff28501df657f37a73ed72afa57cb2e0/review), `reviewer/standard.md` and `developer/handling-comments.md` |
| Reproduction, competing explanations, negative results | [Google SRE book, "Effective Troubleshooting"](https://sre.google/sre-book/effective-troubleshooting/) |
| Name the assumption two failed fixes shared, and test it | [magnus919/agent-skills `systematic-debugging`](https://github.com/magnus919/agent-skills/tree/097dce04badc) (MIT) |
| Don't clear a finding by weakening its check | [google-gemini/gemini-cli, `behavioral-evals/references/fixing.md`](https://github.com/google-gemini/gemini-cli/tree/1ae374fd57f77d95d0860c506b7e0c235cc0e085/.gemini/skills/behavioral-evals) (Apache-2.0) |
| See the test fail first, and reply with the disposition and its evidence | [hoyoungsohn/code-review-google](https://github.com/hoyoungsohn/code-review-google/tree/5abf5c30cbdfe701eb6bfb292c92747357870252) (CC-BY-3.0) and [agentara/skills `engineering-review-feedback`](https://github.com/agentara/skills/tree/950e1bfb11e1df67b46df19804ed85ada9012c33/skills/engineering) (MIT, adapting Google's CC-BY-3.0 text) |
| Say whether a defect is already in the base | [addyosmani/agent-skills](https://github.com/addyosmani/agent-skills/tree/57d90c8b288b) (MIT) |
| Recording alternatives and the reason for a choice | [NASA Systems Engineering Handbook 6.8](https://www.nasa.gov/reference/6-8-decision-analysis/) and [6.7](https://www.nasa.gov/reference/6-7-technical-assessment/) |

wfctl wrote its own wording for each part, so no text is copied from these
sources.
