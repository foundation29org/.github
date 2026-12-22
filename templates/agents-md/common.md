## Working agreement (GitHub Flow)

Every change follows the same flow, whether a person or an agent makes it, locally or in the cloud.

1. **Start from an issue.** If the task has no issue yet, create one with one of the organization's issue templates and fill in every section. Do not open blank issues.
   - Pick the template that fits: 🐛 Bug, 🚀 New feature, ✨ Enhancement, 🛠️ Technical task, 🗺️ Epic or 🔬 Spike.
   - With the GitHub CLI: `gh issue create --template "<template name>" --project "{{project_name}}"`.
   - Every issue must be in the project [{{project_name}}]({{project_url}}). Issues created from the templates in the web UI are added automatically; issues created with the CLI or the API are not, so pass `--project`.
2. **Create a branch** from the default branch: `<type>/<issue-number>-<short-description>`, for example `fix/123-login-timeout`. Never commit to the default branch: it is protected and only accepts pull requests.
3. **Commit in small steps** with [Conventional Commits](https://www.conventionalcommits.org/) messages: `feat:`, `fix:`, `docs:`, `chore:`, `refactor:`, `test:`.
4. **Open a pull request** that links the issue with `Closes #<number>`. Describe what changed and how you verified it. If the change touches the user interface, add before and after screenshots.
5. **Watch the checks.** Run `gh pr checks --watch`. If a check fails, read the log (`gh run view <run-id> --log-failed`), fix the cause, push again and repeat until every check is green. The work is not done while a check is red.
6. **Do not merge your own pull request** unless a person asks you to. A person reviews and merges.
7. **Before you report back, check this file.** If a `TODO(agent)` section asks for something you learned during the task, fill it in, even if the task did not succeed (for example, list what was missing to run the project). Tell the user what you added.

## Security considerations

- Never commit secrets, tokens, connection strings or real environment files. Only `*.sample` files with fake values are committed; real values live in GitHub environments, Azure Key Vault or local files listed in `.gitignore`.
- Do not add a dependency unless the task needs it. Dependabot keeps dependencies up to date through pull requests.
- Code scanning, secret scanning and Dependabot alerts are enabled. Fix alerts through the same flow: issue, branch, pull request.

## Keeping this file up to date

This file has two kinds of content:

- **Blocks between `agents-md:begin` and `agents-md:end` markers** are generated from the repository settings and its CI workflow by [{{generator_repo}}]({{generator_url}}). Do not edit them here: change the CI workflow or the template, and the next sync updates them.
- **Sections marked `TODO(agent)`** are filled in by whoever works on this repository next. Whenever your work teaches you something a `TODO(agent)` section asks for (for example, what the project needs to run locally), replace the marker with what you learned before you finish, even if the task did not ask for it. Keep it short and factual, do not invent anything you have not checked in the code, and tell the user that you updated AGENTS.md. If you are working on a pull request, include the change in it.
