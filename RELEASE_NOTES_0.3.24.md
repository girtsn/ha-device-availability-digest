# Device Availability Digest v0.3.24

The availability and stale sensor monitors no longer ask Home Assistant child devices for an entry type, manufacturer or model. This resolves the corresponding registry warnings and prepares for removal of those compatibility fields in Core 2027.9.

Child names, areas and individual monitoring continue as before. Physical device checks, exclusions, alert timing, pending incidents, stored history and presence rules are unchanged from v0.3.23.

Back up Home Assistant, update through HACS and restart. Keep the existing entry. No YAML or storage changes are needed. To roll back, reinstall v0.3.23 and restart. Older warnings may still appear in a digest covering the time before the update.
