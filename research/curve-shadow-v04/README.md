# Adaptive Curve 0.4 — disposable integration audit

Research only. The original controller and installer remain untouched on this branch. The audit modifies only a temporary copy of the pinned Runtime, compares baseline and candidate installer staging, and runs tests with synthetic decoder/GPIO inputs. No device addresses, credentials or household telemetry are included. No service is started; never use this as an installation bundle.

Base Runtime revision: `4b277da2117304b2af83b6b9447eddb0901e860b`. The observer is a read-only candidate; `write_authorized` is always false.
