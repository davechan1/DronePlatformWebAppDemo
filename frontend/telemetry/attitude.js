import { normalizeQuaternion, quaternionFromHeading, rotateVector } from "./math.js";

// A lightweight FLU attitude marker: forward arrow, transverse wing bar, up
// stem. Its size adapts for legibility; it does not represent the vehicle size.
export function addAttitudeGlyph(viewer, drone, positionForDrone)
{
  const C       = globalThis.Cesium;
  const color   = C.Color.fromCssColorString(/^#[0-9a-f]{6}$/i.test(drone.data.color) ? drone.data.color : "#78e8c6");
  const neutral = C.Color.fromCssColorString("#ecf3ff").withAlpha(0.95);
  const blue    = C.Color.fromCssColorString("#57bfff");
  const axes    = [
    { name: "forward", start: { x: 0, y: 0, z: 0 }, end: { x: 1, y: 0, z: 0 }, width: 8, material: new C.PolylineArrowMaterialProperty(color) },
    { name: "wings", start: { x: 0, y: -0.6, z: 0 }, end: { x: 0, y: 0.6, z: 0 }, width: 3, material: neutral },
    { name: "up", start: { x: 0, y: 0, z: 0 }, end: { x: 0, y: 0, z: 0.65 }, width: 3, material: blue },
  ];

  function attitude()
  {
    if (drone.data.positionValid === false || drone.data.stale)
    {
      return null;
    }
    try
    {
      return drone.data.orientation
        ? normalizeQuaternion(drone.data.orientation)
        : quaternionFromHeading(drone.data.heading);
    }
    catch
    {
      return null;
    }
  }

  return axes.map((axis) =>
  {
    const transform = new C.Matrix4();
    const local     = new C.Cartesian3();
    const endpoints = [new C.Cartesian3(), new C.Cartesian3()];

    function positions()
    {
      const quaternion = attitude();
      if (!quaternion)
      {
        return undefined;
      }
      const position = positionForDrone(drone);
      if (!position || ![position.x, position.y, position.z].every(Number.isFinite))
      {
        return undefined;
      }

      const distance = C.Cartesian3.distance(viewer.camera.positionWC, position);
      const length   = Math.max(20, Math.min(180, distance * 0.035));
      C.Transforms.eastNorthUpToFixedFrame(position, undefined, transform);
      for (let index = 0; index < 2; index += 1)
      {
        const body = index === 0 ? axis.start : axis.end;
        const enu  = rotateVector(quaternion, body);
        local.x    = enu.x * length;
        local.y    = enu.y * length;
        local.z    = enu.z * length;
        C.Matrix4.multiplyByPoint(transform, local, endpoints[index]);
      }
      return endpoints;
    }

    return viewer.entities.add({
      id:   `attitude:${drone.data.id}:${axis.name}`,
      name: `${drone.data.name || drone.data.id} attitude`,
      polyline: {
        show:          new C.CallbackProperty(() => attitude() !== null, false),
        positions:     new C.CallbackProperty(positions, false),
        width:         axis.width,
        material:      axis.material,
        arcType:       C.ArcType.NONE,
        clampToGround: false,
      },
    });
  });
}
