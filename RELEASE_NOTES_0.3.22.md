# Device Availability Digest v0.3.22

## Fewer transient tado radiator valve alerts

- VA-series tado radiator valve connectivity now has a 60-minute minimum before an outage is confirmed. A longer general delay still takes precedence.
- Other devices, bridges and both tado cloud checks keep the configured general delay. Digest windows keep their existing length.
- Pending rows show the effective delay. The first alert reports the elapsed time at confirmation. Brief interruptions can still be reviewed in diagnostic history.
- The monitor uses local registry metadata. No extra polling, firmware assumptions, device commands or history migrations are involved.

## Upgrade and rollback

Back up Home Assistant, update Device Availability Digest in HACS and restart. Keep the existing entry. No YAML or tado integration change is required. Pending timers retain their original start time and confirmed incidents continue normally.

To restore the previous timing, set **Minimum offline delay for tado radiator valves** to **0** in Configure. To roll back the integration, reinstall v0.3.21 and restart. Installation and live notification delivery require separate verification.
