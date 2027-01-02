# Coil position tracking

The tracker subtracts the coil-off ambient reference from each corrected
field reading. The locator matches the resulting field in the saved map
axes. Positions are in centimeters from the measured coil center to the
active magnetometer. The shared loop in `earth_cancel.py` passes completed field samples directly to GlobalCoordinatePositionEstimator. Operating steps are in the
[architecture guide](architecture.md#position-setup).

| Module | Responsibility |
|---|---|
| `coil_model.py` | Two-pole field model and local movement per unit of field change |
| `coil_fit.py` | Fit the model to absolute coil fields at known positions. Requires four distinct locations. |
| `field_lookup.py` | Generate model samples, find candidate positions, and refine matches |
| `position_solver.py` | Numerical solver and local calibration-point checks |
| `measurements.py` | Saved position, ambient-subtracted field, and capture variation |
| `global_coordinate_position_estimator.py` | Capture and edit measurements, manage fits and saves, and choose among matching positions |

In PCB mode, the approximate preview uses a 5 cm coil along map X and
initially chooses the branch on the +X side. It accepts a polarity change
through **Flip preview polarity**. The first successful fit replaces the
preview. Preview positions are marked in live samples and omitted from the
recorded position columns and the inference stream.

The numerical matcher searches the coil model for the residual field and uses
the previous position when available. The locator checks map and correction
compatibility before matching. Mirrored positions can produce the same field,
and in the ideal model an entire circle in the middle plane can match. Fitted-model
startup asks the user to choose when several matches are available. Later
samples use the previous position, and **Switch to** lets the user select
another current match. Local sensitivity and field mismatch do not prove
that a position is accurate or unique.

**Edit** changes the coordinates associated with a captured field. The
browser submits the point index and current `points_revision` to
`POST /locate/edit`. The locator rejects edits from an outdated table or
during field recording. It saves the corrected measurement while the
replacement model is fitting. A restart resumes a pending fit if the saved
map is compatible and contains enough distinct positions.

The locator uses separate revisions for fitting, browser edits, and
selection. Fits run outside the state lock and only publish if their input
revision is still current. The live lookup runs on the acquisition thread.
Saves replace files atomically and retry if their snapshot becomes obsolete.
Point coordinates stay fixed when loading a compatible older MMC map with
reversed magnetic polarity. The current map format is version 3. To move a
version-2 absolute-field map to version 3, back it up, rename
`frame.ambient_field` to `frame.global_axes_coil_off_ambient_field_ut` if the
old key is present, and set `format_version` to `3`. A map with no frame
needs only the version change. Move a home-based map aside and record a new
map before starting the app.

Settings are in `config.py` under `LOCATE_*`. Tests are in
`tests/test_locate.py`, `tests/test_locator_lifecycle.py`, and
`tests/test_saved_calibration.py`.
