# Device Availability Digest v0.3.23

The default offline confirmation delay increases from 5 to **20 minutes** for general devices and API checks. This filters short interruptions and delays the first warning of a persistent fault by 15 minutes under the new defaults.

The digest window still defaults to 20 minutes. The tado radiator valve minimum remains 60 minutes. Home Presence and stale-sensor monitoring are unchanged.

## Upgrade

Back up Home Assistant, update through HACS and restart. Keep your existing integration entry. No YAML changes are needed.

The one-time upgrade applies to the effective general delay when it is missing or set to 5, including a deliberately selected 5. All other configured delays and digest windows are preserved. Pending timers retain their original start time. Confirmed outages and open digest deadlines remain intact.

## Rollback

To restore the previous timing, select **Configure** and set **Offline confirmation delay** to 5 minutes. This setting will persist. If you also need to restore the previous code, reinstall v0.3.22 and restart. Reinstalling older code alone does not reset saved options.
