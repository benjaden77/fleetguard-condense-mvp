# CONFIGURE 2026 submission checklist

Use the latest commit at the head of `submission-v3.2`. Copy the full SHA from that commit page or run `git rev-parse HEAD` after checking out the branch. [Public repository](https://github.com/benjaden77/fleetguard-condense-mvp/tree/submission-v3.2)

| Required material from the readiness review | Where to find it or current status |
| --- | --- |
| Team ID, registered name, members and contact | Copy from the original registration into the organizer's form. Keep private registration details out of the public repo. |
| Project title, target user and mobility problem | [Project brief](PROJECT.md). |
| Condense Pipeline or reviewer access instructions | [Deployment and verification steps](../V3.2-EXECUTION.md). The current v3.2 Pipeline link, reviewer permissions and closed-loop evidence still need confirmation. |
| Architecture diagram | [English architecture PNG](architecture.png). |
| Demo video within five minutes | The final local video is about 4:52 and shows a 491 ms local solver result. The paired v3.1/v3.2 benchmark in this repository is a separate run and reports about 771 ms for v3.2. Check the final share link in a signed-out browser before entering it. |
| Public GitHub URL and full SHA | Use the repository URL and this branch's exact final commit. |
| README, dependencies, environment and data reproduction | [English README](../../README.md) · [中文 README](../../README.zh-CN.md) · [Pinned Kafka dependency](../../condense/requirements.txt). |
| Problem, solution, Condense use, limitations and validation | [Project brief](PROJECT.md) · [Project PDF](project-description.pdf) · [Validation report](VALIDATION.md) · [Validation PDF](validation-results.pdf). |
| Third-party software, assets and license notices | [Third-party notices](THIRD-PARTY.md) · [MIT License](../../LICENSE). |
| Optional hosted app | Supply a verified v3.2 ingress URL if available. The current application Dockerfiles and the local demo are available in the source. |

For the organizer's evidence archive, use the registered team name for the ZIP filename and include `architecture.png` and a real Condense deployment screenshot named `condense-pipeline.png`. The screenshot should show the relevant applications and deployment status with credentials and private details hidden. The project brief and validation PDFs can accompany those two files. [Event overview and deadline](https://www.condense.io/configure-2026)
