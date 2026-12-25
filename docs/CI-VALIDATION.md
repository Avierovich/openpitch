# CI and release validation

GitHub-hosted macOS ARM64 runners can be slow to acquire at peak demand. To
avoid consuming two of them concurrently for each routine PR, the CI policy is:

| Trigger | Linux | Native macOS (ARM64) | Secrets scan |
| --- | --- | --- | --- |
| Routine pull request | Python 3.11 and 3.12 | Python 3.12 | Required |
| Workflow-changing PR / push to main / manual CI / release | Python 3.11 and 3.12 | Python 3.11 and 3.12, serial | Required |

Every selected job must pass; no tests are marked optional and a cancelled
runner does not count as a passed test. The full macOS matrix still runs on
main, before release, and on any PR modifying a workflow. The workflow-policy PR
itself therefore retains full validation. Manual CI can validate the same branch/tag again;
check its reported head SHA before using the results. No current PR's
already-running checks are changed or waived by this policy.

The release workflow calls full CI before publishing the exact release ref to
PyPI. The validation jobs receive no publishing OIDC credential. Only after
all validation jobs succeed can the publishing job start. If the registry
publication workflow is present, it follows successful PyPI publication.

For a code-changing production deployment, first verify the complete CI run
on the intended main commit; if main moves, verify the new commit rather
than reusing earlier checks. A normal daily data refresh commits generated data
with the workflow token, which does not trigger push CI. Do not make the daily
refresh depend on a nonexistent push-CI run for such generated-data commits.

GitHub lists both `macos-15` and `macos-26` as ARM64 runner labels, but changing
to a pinned OS image does not guarantee extra runner capacity. Their `-intel`
variants run on x64 and may be useful for a separate diagnostic; they are **not**
a replacement for native ARM64 validation. See
[GitHub-hosted runners](https://docs.github.com/en/actions/reference/runners/github-hosted-runners).
