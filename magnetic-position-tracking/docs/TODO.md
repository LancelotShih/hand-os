# TODO

## Support Automated Coil-Off Ambient Recapture

- Allow a script or controller to pause tracking, switch the coil off, wait
  for its field to settle, and capture a fresh coil-off ambient measurement
  using the saved global axes.
- Keep the capture API independent of how coil power is controlled. The
  Browser can use manual confirmation. An automated workflow can provide
  its own coil control and confirmation.
- Resume tracking after a successful capture and confirmation that the coil
  is on. Keep the global axes, their date, and map points through recapture.
- Document what recapture can recover. It updates the saved coil-off ambient
  measurement and can realign orientation to a compatible saved map.
