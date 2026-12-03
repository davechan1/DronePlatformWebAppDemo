// ROS orientation maps body FLU axes into geographic ENU axes.
// Geographic positions come directly from the ROS GPS message.
const DEG_TO_RAD = Math.PI / 180;
const RAD_TO_DEG = 180 / Math.PI;

function finiteNumber(value, label)
{
  if (!Number.isFinite(value))
  {
    throw new RangeError(`${label} must be a finite number.`);
  }
  return value;
}

function finiteVector(vector, label)
{
  return {
    x: finiteNumber(vector?.x, `${label}.x`),
    y: finiteNumber(vector?.y, `${label}.y`),
    z: finiteNumber(vector?.z, `${label}.z`),
  };
}

function compassHeading(value)
{
  return ((value % 360) + 360) % 360;
}

export function normalizeQuaternion(quaternion)
{
  const x    = finiteNumber(quaternion?.x, "Quaternion.x");
  const y    = finiteNumber(quaternion?.y, "Quaternion.y");
  const z    = finiteNumber(quaternion?.z, "Quaternion.z");
  const w    = finiteNumber(quaternion?.w, "Quaternion.w");
  const norm = Math.hypot(x, y, z, w);
  if (!Number.isFinite(norm) || norm === 0)
  {
    throw new RangeError("Quaternion must have a finite, nonzero norm.");
  }
  return { x: x / norm, y: y / norm, z: z / norm, w: w / norm };
}

export function rotateVector(quaternion, vector)
{
  const q  = normalizeQuaternion(quaternion);
  const v  = finiteVector(vector, "Vector");
  const tx = 2 * (q.y * v.z - q.z * v.y);
  const ty = 2 * (q.z * v.x - q.x * v.z);
  const tz = 2 * (q.x * v.y - q.y * v.x);
  return finiteVector({
    x: v.x + q.w * tx + q.y * tz - q.z * ty,
    y: v.y + q.w * ty + q.z * tx - q.x * tz,
    z: v.z + q.w * tz + q.x * ty - q.y * tx,
  }, "Rotated vector");
}

// Display aviation angles: heading clockwise from north, roll right wing down,
// pitch nose up. Positive pitch is the negative of ROS FLU Euler pitch.
// At exactly vertical pitch, heading and roll are intrinsically ambiguous;
// the quaternion, rather than these display angles, is used for map rendering.
export function orientationAngles(quaternion)
{
  const q        = normalizeQuaternion(quaternion);
  const yaw      = Math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z));
  const roll     = Math.atan2(2 * (q.w * q.x + q.y * q.z), 1 - 2 * (q.x * q.x + q.y * q.y));
  const sinPitch = Math.max(-1, Math.min(1, 2 * (q.w * q.y - q.z * q.x)));
  return {
    heading: compassHeading(90 - yaw * RAD_TO_DEG),
    roll:    roll * RAD_TO_DEG,
    pitch:   -Math.asin(sinPitch) * RAD_TO_DEG,
  };
}

export function quaternionFromHeading(heading)
{
  const yaw = (90 - compassHeading(finiteNumber(heading, "Heading"))) * DEG_TO_RAD;
  return { x: 0, y: 0, z: Math.sin(yaw / 2), w: Math.cos(yaw / 2) };
}
