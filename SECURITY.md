# Security and data handling

Home Control is intended for private use behind a trusted network boundary. Keep the demo on loopback. Use private HTTPS for remote access. The live dashboard uses an owner password and sessions. Anyone with owner access can create agent tokens and configure integrations. Leave controls disabled until you have verified the mapping for your equipment.

Keep the data directory outside the checkout. It contains credentials protected with Windows DPAPI or a local Fernet key on Unix, the owner password hash, the session key, permissions, device identifiers, activity and SQLite readings. History and operational records can reveal occupancy and are not encrypted by the app. A copy of the Unix storage key alongside the encrypted files can unlock them. Restrict access to all these files and encrypt backups.

The application keeps measurements locally. Plan disk space and backups. Vendor connections contact their respective providers. An assistant can pass authorized data to its own provider. Review the grants and any optional reference documents before connecting it.

Do not rely on the dashboard for emergency alerts, equipment protection or freeze prevention. Collection can be delayed by connectivity, provider limits or host downtime. Use the manufacturer’s controls and independent monitoring as appropriate.

To report a sensitive issue, use the repository’s private vulnerability reporting option if available. Otherwise open an issue requesting a private contact channel without including details. Never post credentials, authorization QR codes, raw logs, backups, device IDs or real household screenshots.
