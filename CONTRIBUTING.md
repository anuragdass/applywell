# Contributing

Open an issue before a larger change, so that we agree on it first. Small fixes can go straight to a pull request.

- Everything runs in containers. The commands for the checks are in the README under [Development](README.md#development), and GitHub runs the same ones for every pull request.
- A change comes with tests for what it does and for how it fails. Tests never call a live AI model, mail server or employer.
- Migrations are generated from the models, never written or edited by hand.
- Every AI call goes through LangChain, and its answer is a validated Pydantic model.
- Nothing may guess a fact about a person, get around a CAPTCHA, or send anything that the person did not allow.
- Never put a real resume, a real application, a key or a password into an issue, a test or a commit.
- Commit messages follow [Conventional Commits](https://www.conventionalcommits.org).

Your contribution is released under the [MIT License](LICENSE).
