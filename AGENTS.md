# Publishing milestones

Define explicit acceptance criteria and stop at the authorized milestone. Preserve user changes and establish ownership before staging existing work. Use parallel agents where useful and supported. Agree on shared interfaces and assign file ownership before parallel implementation.

Require independent review for significant changes. Run the complete regression suite offline. Check that all implementation files, fixtures and tests are tracked and rerun verification from the committed snapshot. Deployments and live provider calls require explicit authorization.

Use milestone branches, stage reviewed paths explicitly, inspect the staged diff for secrets and use logical, descriptive commits. Push successfully verified milestones. Integrate with the approved base branch while respecting branch protection, and annotate and push a milestone tag on the verified integrated commit. Never force-push, overwrite history or publish an incomplete milestone as completed.
