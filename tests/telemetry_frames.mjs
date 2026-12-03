// Run with Node.js: node tests/telemetry_frames.mjs
import assert from "node:assert/strict";
import { rosOrientationToEnu } from "../frontend/telemetry/frames.js";
import { orientationAngles, rotateVector } from "../frontend/telemetry/math.js";

const near = (actual, expected, tolerance = 1e-9) =>
{
  assert.ok(Math.abs(actual - expected) <= tolerance, `${actual} != ${expected}`);
};
const vectorNear = (actual, expected) =>
{
  for (const axis of ["x", "y", "z"])
  {
    near(actual[axis], expected[axis]);
  }
};
const identity = { x: 0, y: 0, z: 0, w: 1 };
const forward  = { x: 1, y: 0, z: 0 };
const left     = { x: 0, y: 1, z: 0 };
const up       = { x: 0, y: 0, z: 1 };

// The correction acts on the world frame: X becomes south, Y becomes east,
// and Z remains up. All three body axes must follow the same world rotation.
const correctedIdentity = rosOrientationToEnu(identity);
vectorNear(rotateVector(correctedIdentity, forward), { x: 0, y: -1, z: 0 });
vectorNear(rotateVector(correctedIdentity, left), { x: 1, y: 0, z: 0 });
vectorNear(rotateVector(correctedIdentity, up), up);
assert.deepEqual(identity, { x: 0, y: 0, z: 0, w: 1 }, "Conversion must not mutate the ROS message");

// Raw Unreal yaw [0, 90, 180, 270] arrives as wrapped ROS yaw [90, 0, -90, 180].
// Their geographic headings are [90, 180, 270, 0]; these inputs are ROS quaternions.
const cardinals = [
  {
    quaternion: { x: 0, y: 0, z: Math.SQRT1_2, w: Math.SQRT1_2 },
    heading:    90,
    direction:  { x: 1, y: 0, z: 0 },
  },
  {
    quaternion: identity,
    heading:    180,
    direction:  { x: 0, y: -1, z: 0 },
  },
  {
    quaternion: { x: 0, y: 0, z: -Math.SQRT1_2, w: Math.SQRT1_2 },
    heading:    270,
    direction:  { x: -1, y: 0, z: 0 },
  },
  {
    quaternion: { x: 0, y: 0, z: 1, w: 0 },
    heading:    0,
    direction:  { x: 0, y: 1, z: 0 },
  },
];
for (const { quaternion, heading, direction } of cardinals)
{
  const converted = rosOrientationToEnu(quaternion, "cesium-unreal");
  const angles    = orientationAngles(converted);
  near(angles.heading, heading);
  near(angles.roll, 0);
  near(angles.pitch, 0);
  vectorNear(rotateVector(converted, forward), direction);
}

// Independently specified input: yaw 90°, ROS pitch -30°, roll 20°.
// Expected ENU basis comes from Ry(-30°) Rx(20°), with geographic yaw 0°.
// A body-frame (post-multiplied) correction produces different roll/pitch and
// different basis vectors, even though it passes the level cardinal cases.
const mixedAttitude = {
  x: 0.2988362387301198,
  y: -0.06162841671621935,
  z: 0.7044160264027586,
  w: 0.6408563820557885,
};
const expectedBasis = [
  { x: 0.8660254037844386,   y: 0,                   z: 0.5 },
  { x: -0.17101007166283433, y: 0.9396926207859084,  z: 0.29619813272602386 },
  { x: -0.4698463103929542,  y: -0.3420201433256687, z: 0.8137976813493738 },
];
const convertedMixed = rosOrientationToEnu(mixedAttitude);
const mixedAngles    = orientationAngles(convertedMixed);
near(mixedAngles.heading, 90);
near(mixedAngles.roll, 20);
near(mixedAngles.pitch, 30);
for (const [index, axis] of [forward, left, up].entries())
{
  vectorNear(rotateVector(convertedMixed, axis), expectedBasis[index]);
}

const bodyVelocity      = { x: 3, y: -4, z: 5 };
const originalVelocity  = rotateVector(mixedAttitude, bodyVelocity);
const convertedVelocity = rotateVector(convertedMixed, bodyVelocity);
const expectedVelocity  = {};
for (const axis of ["x", "y", "z"])
{
  expectedVelocity[axis] = 3 * expectedBasis[0][axis] - 4 * expectedBasis[1][axis] + 5 * expectedBasis[2][axis];
}
vectorNear(convertedVelocity, expectedVelocity);
near(convertedVelocity.z, originalVelocity.z, 1e-12);
near(Math.hypot(...Object.values(convertedVelocity)), Math.hypot(3, -4, 5));

// Genuine ENU publishers opt out; normalization is still required in either
// mode, including an equivalent quaternion with every component negated.
for (const orientationFrame of ["cesium-unreal", "enu"])
{
  const expected = orientationFrame === "enu" ? mixedAttitude : convertedMixed;
  for (const scale of [4, -7])
  {
    const scaled    = Object.fromEntries(Object.entries(mixedAttitude).map(([key, value]) => [key, value * scale]));
    const converted = rosOrientationToEnu(scaled, orientationFrame);
    near(Math.hypot(converted.x, converted.y, converted.z, converted.w), 1);
    for (const axis of [forward, left, up])
    {
      vectorNear(rotateVector(converted, axis), rotateVector(expected, axis));
    }
  }
}
assert.deepEqual(rosOrientationToEnu(identity, "enu"), identity);
near(orientationAngles(rosOrientationToEnu(mixedAttitude, "enu")).heading, 0);

for (const orientationFrame of ["", "ENU", "ned", null, 0, true, {}])
{
  assert.throws(() => rosOrientationToEnu(identity, orientationFrame), RangeError);
}
for (const quaternion of [null, {}, { ...identity, x: NaN }, { ...identity, w: Infinity }, { x: 0, y: 0, z: 0, w: 0 }])
{
  for (const orientationFrame of ["cesium-unreal", "enu"])
  {
    assert.throws(() => rosOrientationToEnu(quaternion, orientationFrame), RangeError);
  }
}
console.log("Telemetry frame checks passed: world-frame correction, cardinal headings, independent mixed-attitude basis, speed/up preservation, ENU bypass and invalid inputs.");
