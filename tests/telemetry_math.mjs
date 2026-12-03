// Run with Node.js: node tests/telemetry_math.mjs
import assert from "node:assert/strict";
import * as math from "../frontend/telemetry/math.js";

const near = (actual, expected, tolerance = 1e-9) =>
{
  assert.ok(Math.abs(actual - expected) <= tolerance, `${actual} != ${expected}`);
};
const vectorNear = (actual, expected, tolerance = 1e-9) =>
{
  for (const axis of ["x", "y", "z"])
  {
    near(actual[axis], expected[axis], tolerance);
  }
};
const identity = { x: 0, y: 0, z: 0, w: 1 };
const forward  = { x: 1, y: 0, z: 0 };
const north    = math.quaternionFromHeading(0);

assert.deepEqual(math.normalizeQuaternion({ x: 0, y: 0, z: 0, w: 4 }), identity);
vectorNear(math.rotateVector(north, forward), { x: 0, y: 1, z: 0 });
for (const heading of [0, 90, 180, 270])
{
  const angles = math.orientationAngles(math.quaternionFromHeading(heading));
  near(angles.heading, heading);
  near(angles.roll, 0);
  near(angles.pitch, 0);
}
near(math.orientationAngles(math.quaternionFromHeading(-90)).heading, 270);
near(math.orientationAngles(math.quaternionFromHeading(720)).heading, 0);

const pitchUp   = { x: 0, y: -Math.sin(Math.PI / 12), z: 0, w: Math.cos(Math.PI / 12) };
const rollRight = { x: Math.sin(Math.PI / 18), y: 0, z: 0, w: Math.cos(Math.PI / 18) };
near(math.rotateVector(pitchUp, forward).z, 0.5);
near(math.orientationAngles(pitchUp).pitch, 30);
near(math.orientationAngles(rollRight).roll, 20);
assert.ok(math.rotateVector(rollRight, { x: 0, y: -1, z: 0 }).z < 0);
// Independently specified body FLU attitude: yaw 90°, ROS pitch -30°, roll 20°.
const fullAttitude = {
  x: 0.2988362387301198,
  y: -0.06162841671621935,
  z: 0.7044160264027586,
  w: 0.6408563820557885,
};
const fullAngles   = math.orientationAngles(fullAttitude);
near(fullAngles.heading, 0);
near(fullAngles.pitch, 30);
near(fullAngles.roll, 20);
vectorNear(math.rotateVector(fullAttitude, { x: 8, y: 0, z: 0 }),
           { x: 0, y: 8 * Math.cos(Math.PI / 6), z: 4 });

for (const invalid of [null, {}, { ...identity, x: NaN }, { ...identity, w: Infinity }, { x: 0, y: 0, z: 0, w: 0 }])
{
  assert.throws(() => math.normalizeQuaternion(invalid), RangeError);
}
assert.throws(() => math.rotateVector(identity, { x: "3", y: 0, z: 0 }), RangeError);
assert.throws(() => math.quaternionFromHeading(Infinity), RangeError);
console.log("Telemetry math checks passed: quaternion validation, body-to-ENU velocity, heading and aviation attitude, invalid data.");
