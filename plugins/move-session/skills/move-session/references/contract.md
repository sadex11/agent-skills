# move-session for other programs (contract 1)

A program such as the Herdr sidebar runs these **on the machine where the session runs**. `<t>` is the session's hc
terminal there. Every answer is one JSON object with `contract: 1`; exit code 0 means `ok`.

| Command | Does | Answer |
|---|---|---|
| `plan <target> --terminal <t> --json [--when-idle]` | checks only, changes nothing | `ok`, `checks: [{check, ok, level: ok\|warn\|block, detail}]`, `cwd`, `dst_cwd`, `mode`, `renamed`, `size_kb`, `git: {head, branch, dirty, untracked}` or null |
| `go <target> --terminal <t> --json [--when-idle] [--note wait\|continue] [--label K=V]…` | checks again, starts the move, returns at once | the same plus `job` (null when refused) or `error` |
| `status --json [--job <id>]` | nothing | `jobs: [{job, terminal, target, step, ok, stopped, address, dst_cwd, error, warning, log, started}]`, the last 20 |
| `cancel <job> --json` | stops a move before the original is stopped | `ok`, `message` |

- `mode`: `copy`, `worktree`, `clone`, `shared`, `transcript` or `transcript-only`.
- `step`: `queued`, `waiting`, `copying`, `starting`, `confirming`, `stopping`, then `done`, `failed` or `cancelled`.
  `ok` is null until then.
- `stopped` is true once the original has ended. A failed move with `stopped: false` left it running.
- `address` is the new terminal as the source machine names it.
- `--when-idle` accepts a working session and moves it when its turn ends.
