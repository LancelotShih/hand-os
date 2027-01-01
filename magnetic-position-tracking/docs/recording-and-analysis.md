# Recording and analysis

Records and plots a run.

| File | Public names | Job |
|---|---|---|
| `data_log.py` | `DataLog`, `RAW_COLUMNS` | One folder per log in `data/logs/<start time>/`: `raw.csv` (every raw acquisition read), `samples.csv` (one row per completed primary field sample), `info.json` (status at start). Handled write errors end the active log. |
| `schema.py` | `RAW_COLUMNS`, `SAMPLE_COLUMNS`, `read_samples`, `format_cells`, `sample_row` | Shared CSV format, five-decimal cell formatting, field sample serialization and reading. |
| `log_plot.py` | `write_plot` | Draws a log as a self-contained `plot.html`. CLI: `python3 -m magtrack_src.recording.log_plot data/logs/<name>`. |

- **Used by:** `earth_cancel.py` for acquisition, and `web/server.py` for recording controls and files.
- **Adding a logged field:** add a column in `schema.SAMPLE_COLUMNS` and its value in `schema.sample_row`.
- **Tests:** `tests/test_data_log.py`.

Writes and flushes are synchronous on the acquisition thread. Each CSV describes the selected hardware’s primary magnetic field.

`start` transfers file ownership to the active recording only after metadata,
CSV headers and header flushes succeed. An `OSError` closes local CSV handles,
sets the status error, and propagates to the caller. Partial attempt folders
are retained; retry uses a new folder. See the architecture's
[failure handling](architecture.md#threads-locks-and-failure-handling)
for the operating behavior.

`info.json` is not a full configuration snapshot or event history. Later bias,
reference, calibration and model changes are not completely reconstructible.
Raw timestamps use IMU acquisition time. Sample fields are rounded before logging.

Position samples include XYZ, quaternion orientation, and history/ambiguity
flags. The generated `plot.html` embeds an interactive 3D playback with a
time slider and a trace of estimated positions. Red dashed path sections mark
ambiguous estimates selected using the previous position; missing estimates
and long gaps break the trace. The path is an estimate, not ground truth, and
the lookup's sampled alternatives are not saved.

## Bench diagnostic visibility

| Question | Available now | Useful additions |
|---|---|---|
| Which hardware and settings were in use? | PCB bus, mux, channel, and addresses at launch. Status and recording-start metadata include corrections, bias, and frame/reference/correction IDs. | Include the full endpoint, device IDs, sensor ranges and rates, mounting matrix, and software revision together in recording metadata. |
| Was the board moving too fast or did timing slip? | Raw accelerometer and gyro, acquisition times, live gap and clip counters, reconnect warnings, and stderr I²C retries. | Timestamp clipping and reconnect events and include PCB MMC acquisition age and magnetometer-to-pose timing for each sample. |
| Did the tumble cover the sensor's range? | Live coverage, swing, and fast-turn rejection. The last saved attempt retains the fit inputs and result, visible under **Magnetometer fit**. | Keep time-tagged attempts with accepted/rejected counts, coverage, and mounting quality for before/after comparisons. |
| Which magnetic field was present? | Raw and corrected vectors, expected ambient vector and residual, reference age, and software coil state. | Record capture start/finish, quiet-window statistics, map-frame coil field, and commanded coil polarity. Coil current and physical power require operator notes or independent measurement. |
| Did the modeled position match the bench? | Saved map points and live position candidates. Recordings include fitted-map XYZ, ambiguity, and history flags. | Record model parameters/revision, preview position, candidate mismatch and manual switches. Add time markers with measured XYZ, board pose, active magnetometer, and nearby steel or magnets. |
| Was the pause in acquisition or in the browser? | Recorded sensor times and a live stream sequence/timestamp. | Capture receive intervals, sequence gaps, and render timing at the browser, alongside acquisition times. |
