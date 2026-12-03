import { normalizeQuaternion } from "./math.js";

export const ROS_ORIENTATION_FRAMES = Object.freeze(["cesium-unreal", "enu"]);

// Raw Cesium-for-Unreal vectors use ESU: (E, N, U) = (X, -Y, Z).
// This function receives /fleet/V/odom, not a raw Unreal quaternion. AirSim
// preserves Unreal X/Y as its nominal NED X/Y; the ROS wrapper then applies
// NED -> ENU and FRD -> FLU. Its resulting world axes are south/east/up.
// The remaining world-frame conversion is (E, N, U) = (odomY, -odomX, odomZ),
// a -90 degree rotation about up. Pre-multiply so body roll/pitch are retained.
export function rosOrientationToEnu(quaternion, orientationFrame = "cesium-unreal")
{
  if (!ROS_ORIENTATION_FRAMES.includes(orientationFrame))
  {
    throw new RangeError("Attitude frame must be cesium-unreal or enu.");
  }
  const q = normalizeQuaternion(quaternion);
  if (orientationFrame === "enu")
  {
    return q;
  }

  const half = Math.SQRT1_2;
  // q_ENU = (0, 0, -sin(pi/4), cos(pi/4)) * q_ROS.
  return {
    x: half * (q.x + q.y),
    y: half * (q.y - q.x),
    z: half * (q.z - q.w),
    w: half * (q.w + q.z),
  };
}
