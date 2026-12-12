# Deployment draft
Keep credentials in a private environment file with mode 0600.
Run as a dedicated unprivileged service account.
Keep OANDA_PAPER_ORDERS_ENABLED=0.
Before restart reconcile outstanding intents and verify broker state.
Do not enable execution until integration and profitability gates pass.
