// Geographic sampling and steady-field advection. No Cesium dependency.
const DEGREES = 180 / Math.PI;
const WGS84_A = 6378137;
const WGS84_E = 0.0066943799901413165;

export function validateMetadata(metadata)
{
  const { width, height, bounds, levels } = metadata;
  if (!Number.isInteger(width) || !Number.isInteger(height) || width < 2 || height < 2 ||
      width * height > 4000000 || !bounds ||
      ![bounds.west, bounds.south, bounds.east, bounds.north].every(Number.isFinite) ||
      bounds.west >= bounds.east || bounds.south >= bounds.north ||
      !Array.isArray(levels) || !levels.length || !levels.every(Number.isFinite) ||
      metadata.units !== "m/s")
  {
    throw new Error("The wind field metadata is not a supported geographic grid in m/s.");
  }
  return metadata;
}

export function decodeField(buffer, metadata)
{
  const length = metadata.width * metadata.height * 4;
  if (buffer.byteLength !== length * 4)
  {
    throw new Error("The wind field download has an unexpected size.");
  }
  // The HTTP format explicitly specifies little endian, independently of host CPU.
  const view = new DataView(buffer);
  const data = new Float32Array(length);
  for (let index = 0; index < length; index += 1)
  {
    data[index] = view.getFloat32(index * 4, true);
  }
  return { ...metadata, data };
}

export function sampleField(field, longitude, latitude, result = new Float64Array(4))
{
  const { bounds, width, height, data } = field;
  const x = (longitude - bounds.west) / (bounds.east - bounds.west) * (width - 1);
  const y = (latitude - bounds.south) / (bounds.north - bounds.south) * (height - 1);
  if (x < 0 || y < 0 || x > width - 1 || y > height - 1)
  {
    return null;
  }

  const x0 = Math.min(width - 2, Math.floor(x));
  const y0 = Math.min(height - 2, Math.floor(y));
  const tx = x - x0;
  const ty = y - y0;
  result.fill(0);

  for (let row = 0; row < 2; row += 1)
  {
    for (let column = 0; column < 2; column += 1)
    {
      const weight = (column ? tx : 1 - tx) * (row ? ty : 1 - ty);
      const offset = ((y0 + row) * width + x0 + column) * 4;
      if (weight === 0)
      {
        continue;
      }
      for (let component = 0; component < 4; component += 1)
      {
        if (!Number.isFinite(data[offset + component]))
        {
          return null;
        }
        result[component] += data[offset + component] * weight;
      }
    }
  }
  return result;
}

function angularVelocity(latitude, east, north, result)
{
  const radians     = latitude / DEGREES;
  const sine        = Math.sin(radians);
  const denominator = Math.sqrt(1 - WGS84_E * sine * sine);
  const prime       = WGS84_A / denominator;
  const meridian    = WGS84_A * (1 - WGS84_E) / denominator ** 3;

  result[0] = east / (prime * Math.cos(radians)) * DEGREES;
  result[1] = north / meridian * DEGREES;
  return result;
}

export function tracePath(field, longitude, latitude, maxSteps = 80)
{
  const sample   = new Float64Array(4);
  const midpoint = new Float64Array(4);
  const rate     = new Float64Array(2);
  const points   = [];
  const cellSize = Math.min(
    (field.bounds.east - field.bounds.west) / (field.width - 1) * 111000 * Math.cos(latitude / DEGREES),
    (field.bounds.north - field.bounds.south) / (field.height - 1) * 111000,
  );
  let elapsed = 0;

  for (let step = 0; step <= maxSteps; step += 1)
  {
    if (!sampleField(field, longitude, latitude, sample))
    {
      break;
    }
    const speed = Math.hypot(sample[0], sample[1]);
    if (speed < 0.05)
    {
      break;
    }
    points.push({ longitude, latitude, elevation: sample[3], speed, time: elapsed });
    // At most half a grid cell per step; midpoint integration follows U/V,
    // rather than interpolating compass angles or inventing decorative curves.
    const delta = Math.min(4, cellSize * 0.5 / speed);
    angularVelocity(latitude, sample[0], sample[1], rate);
    const middleLongitude = longitude + rate[0] * delta * 0.5;
    const middleLatitude  = latitude + rate[1] * delta * 0.5;
    if (!sampleField(field, middleLongitude, middleLatitude, midpoint))
    {
      break;
    }
    angularVelocity(middleLatitude, midpoint[0], midpoint[1], rate);
    longitude += rate[0] * delta;
    latitude  += rate[1] * delta;
    elapsed   += delta;
  }
  return points;
}

export function seededRandom(seed = 137)
{
  return () =>
  {
    seed |= 0;
    seed  = seed + 0x6D2B79F5 | 0;
    let value = Math.imul(seed ^ seed >>> 15, 1 | seed);
    value    ^= value + Math.imul(value ^ value >>> 7, 61 | value);
    return ((value ^ value >>> 14) >>> 0) / 4294967296;
  };
}

export function windFromBearing(east, north)
{
  return (Math.atan2(-east, -north) * DEGREES + 360) % 360;
}

export function adaptiveTrailCount(cameraHeight, density, maximum)
{
  const base = cameraHeight > 20000 ? 1400 : cameraHeight > 8000 ? 1700 : 2100;
  return Math.min(maximum, Math.max(200, Math.round(base * density)));
}

export function visibleTailSeconds(cameraHeight)
{
  // A wider view shows more of each particle's past path, without changing its
  // velocity or the physical wind readings. Keep short, distinct local trails.
  return Math.max(26, Math.min(180, cameraHeight / 600));
}

export function focusedTrailBounds(bounds, view)
{
  if (!view || ![view.west, view.south, view.east, view.north].every(Number.isFinite) ||
      view.west >= view.east || view.south >= view.north)
  {
    return null;
  }
  const paddingX = Math.max(0.015, (view.east - view.west) * 0.3);
  const paddingY = Math.max(0.015, (view.north - view.south) * 0.3);
  const focus    = {
    west:  Math.max(bounds.west, view.west - paddingX),
    south: Math.max(bounds.south, view.south - paddingY),
    east:  Math.min(bounds.east, view.east + paddingX),
    north: Math.min(bounds.north, view.north + paddingY),
  };
  const fieldArea = (bounds.east - bounds.west) * (bounds.north - bounds.south);
  const focusArea = (focus.east - focus.west) * (focus.north - focus.south);
  if (focus.east <= focus.west || focus.north <= focus.south || focusArea >= fieldArea * 0.65)
  {
    return null;
  }
  return focus;
}
