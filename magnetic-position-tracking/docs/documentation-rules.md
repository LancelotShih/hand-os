# Documentation Rules

- Name the part. Use **IMU** for acceleration, rotation rate, and board pose.
  Use **magnetometer** for magnetic measurements. Use **PCB** or **board**
  for the assembly.
- Name the coordinate system. Use **magnetometer coordinates** for the field
  as reported by the magnetometer, **IMU coordinates** for the directions
  fixed to the IMU, and **global coordinates** for the saved map. Describe
  the internal **gravity-leveled coordinates** when explaining the orientation
  filter.
- Name both ends of each transform. The **magnetometer-to-IMU transform**
  expresses a magnetic vector in IMU coordinates. The measurement-time IMU
  pose then rotates that vector into global coordinates.
- Use **Coil-Off Ambient Field** for the physical background and **Saved
  Coil-Off Ambient Measurement** for the vector the app subtracts. In the
  Browser, label the live vector **Measured Field Rotated to Global Coordinates**.
- Use **vector** for the magnetic quantity and **Browser** for the interface.
  Capitalize diagram titles. Put a brief coordinate legend before the first
  diagram that uses frame names.
- Give each diagram a clear purpose. Put input and output labels on the
  connecting arrows. Describe the work inside each block. Route connectors
  without crossings where possible, and use matching `(*)` and `(**)`
  markers to connect blocks to their method notes.
- Explain how the method works in plain sentences. Include concrete examples
  where they clarify behavior. Keep implementation edge cases out of the
  newcomer diagrams.
