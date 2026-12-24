## 1. Declaration

State, here in the conversation, three things — at the **global** level, the way the plan as a whole framed them:

- **Expected:** the image of done the plan (or the current stage) aimed at — artifact, observation, status, measurement.
- **Actual:** what was actually produced — output, error, partial result, missing artifact.
- **Mismatch:** one or two sentences naming the gap between expected and actual.

Do not yet try to explain the cause. Cause is what investigation will find. Declaration only fixes that there **is** a divergence and frames it.

Record it: `agentctl declare --session <id> --expected … --actual … --mismatch …` (the engine refuses `investigate`/`critique`/`replan` until this exists). A small-change session holds no plan: its Expected is the done criterion it was handed (a linked child's norm) and it closes the difficulty with `replan` without a plan (no `--plan`).
