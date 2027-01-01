# hand-os

Tooling for hand-os, on a Raspberry Pi.

| Folder | What it is |
|---|---|
| `magnetic-position-tracking/` | Captures ambient field with the coil off, then estimates 3D position from the remaining field with the coil on. PCB mode uses an ICM-20600 and MMC5983MA. Legacy ICM-20948 mode is the CLI default. See `magnetic-position-tracking/docs/CLAUDE.md` before working there. |

Setup, operation, current behavior, and package-guide links are maintained in
`magnetic-position-tracking/docs/architecture.md`.
Historical reviews and plans are in `magnetic-position-tracking/docs/trash/`.

Older experiments (`icm20948-tool`, `icm20948-visualizer`, `em-driver`, `em-localizer`,
`em-steady`) were removed in commit `0c52c77`. They are only in git history. Their
magnetometer axis map is wrong, so don't revive their math without checking it.
