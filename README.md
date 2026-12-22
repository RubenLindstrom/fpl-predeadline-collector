# fpl-predeadline-collector

Collects public information before every Fantasy Premier League deadline – FPL player status, news and transfer
counts, predicted line-ups, BBC Sport Premier League headlines and bookmaker team and goalscorer odds – as timestamped snapshots,
denser closer to the deadline (`config.yaml`). Runs on GitHub Actions; one run loops through the last 30 hours and
hands over to a new run before the job time limit. Snapshots are pushed to a private repository; nothing is stored
here except the code and a daily heartbeat.

Repository settings: secret `DATA_DEPLOY_KEY` (write deploy key of the data repo), secret `THE_ODDS_API_KEY`,
variables `DATA_REPO` (owner/name) and `DATA_BRANCH`.
