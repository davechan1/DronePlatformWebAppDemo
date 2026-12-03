import { adaptiveTrailCount, seededRandom, tracePath, visibleTailSeconds } from "./utils.js?v=wind-3";

const MAX_TRAILS = 4200;
const MAX_STEPS  = 80;
const STRIDE     = 7;
const MAX_TAIL   = 180;

const VERTEX_SHADER = `
in vec3 position;
in vec4 motion;
out vec4 v_motion;
void main()
{
  v_motion    = motion;
  gl_Position = czm_modelViewProjection * vec4(position, 1.0);
}`;

const FRAGMENT_SHADER = `
in vec4 v_motion;
uniform float u_time;
uniform float u_opacity;
uniform float u_tail;
vec3 windColor(float speed)
{
  vec3 cyan   = vec3(0.16, 0.76, 1.00);
  vec3 green  = vec3(0.25, 0.91, 0.58);
  vec3 lime   = vec3(0.82, 0.94, 0.28);
  vec3 yellow = vec3(1.00, 0.77, 0.18);
  vec3 orange = vec3(1.00, 0.44, 0.16);
  vec3 pink   = vec3(0.92, 0.28, 0.65);
  if (speed < 5.0)  return mix(cyan, green, speed / 5.0);
  if (speed < 10.0) return mix(green, lime, (speed - 5.0) / 5.0);
  if (speed < 15.0) return mix(lime, yellow, (speed - 10.0) / 5.0);
  if (speed < 20.0) return mix(yellow, orange, (speed - 15.0) / 5.0);
  return mix(orange, pink, clamp((speed - 20.0) / 5.0, 0.0, 1.0));
}
void main()
{
  float head = mod(u_time + v_motion.z, v_motion.y + u_tail);
  float age  = head - v_motion.x;
  if (age < 0.0 || age > u_tail) discard;
  float fade = smoothstep(0.0, 1.5, age) * (1.0 - smoothstep(0.0, u_tail, age));
  fade      *= smoothstep(0.0, 4.0, v_motion.x) * smoothstep(0.0, 4.0, v_motion.y - v_motion.x);
  out_FragColor = vec4(windColor(v_motion.w), fade * u_opacity);
}`;

export async function prepareTrails(field, signal, focus = null)
{
  const Cesium   = window.Cesium;
  const random   = seededRandom();
  const bounds   = field.bounds;
  const center   = Cesium.Cartesian3.fromDegrees((bounds.west + bounds.east) / 2,
                                                (bounds.south + bounds.north) / 2, 0);
  const model    = Cesium.Transforms.eastNorthUpToFixedFrame(center);
  const inverse  = Cesium.Matrix4.inverseTransformation(model, new Cesium.Matrix4());
  const vertices = new Float32Array(MAX_TRAILS * MAX_STEPS * 2 * STRIDE);
  const counts   = [];
  const world    = new Cesium.Cartesian3();
  const local    = new Cesium.Cartesian3();
  let offset     = 0;

  for (let attempt = 0; attempt < MAX_TRAILS * 4 && counts.length < MAX_TRAILS; attempt += 1)
  {
    if (attempt % 100 === 0)
    {
      await new Promise((resolve) => setTimeout(resolve, 0));
      signal.throwIfAborted();
    }
    // Retain regional coverage while concentrating most of the same fixed
    // vertex budget around a close camera view. No extra wind data is fetched.
    const seed      = focus && attempt % 5 !== 0 ? focus : bounds;
    const longitude = seed.west + random() * (seed.east - seed.west);
    const latitude  = seed.south + random() * (seed.north - seed.south);
    const path      = tracePath(field, longitude, latitude, MAX_STEPS);
    const lifetime  = path.at(-1)?.time || 0;
    if (path.length < 9 || lifetime < 20)
    {
      continue;
    }
    const phase = random() * (lifetime + MAX_TAIL);
    for (let index = 0; index < path.length - 1; index += 1)
    {
      for (const point of [path[index], path[index + 1]])
      {
        Cesium.Cartesian3.fromDegrees(point.longitude, point.latitude, point.elevation,
                                      Cesium.Ellipsoid.WGS84, world);
        Cesium.Matrix4.multiplyByPoint(inverse, world, local);
        vertices[offset++] = local.x;
        vertices[offset++] = local.y;
        vertices[offset++] = local.z;
        vertices[offset++] = point.time;
        vertices[offset++] = lifetime;
        vertices[offset++] = phase;
        vertices[offset++] = point.speed;
      }
    }
    counts.push(offset / STRIDE);
  }
  if (!counts.length)
  {
    throw new Error("This wind slice has no continuous valid flow to animate.");
  }
  // The conservative world-space sphere includes every path elevation, so
  // Cesium can cull the whole layer without culling individual streamlines.
  const radius = Math.hypot((bounds.east - bounds.west) * 111320,
                            (bounds.north - bounds.south) * 111320) + 10000;
  return {
    vertices: vertices.subarray(0, offset),
    counts,
    model,
    sphere:   new Cesium.BoundingSphere(center, radius),
  };
}

export class WindPrimitive
{
  constructor(scene, prepared, options)
  {
    this.scene     = scene;
    this.prepared  = prepared;
    this.options   = options;
    this.command   = null;
    this.vertex    = null;
    this.shader    = null;
    this.elapsed   = 0;
    this.previous  = performance.now();
    this.destroyed = false;
    this.show      = true;
  }

  createCommand(context)
  {
    const C      = window.Cesium;
    const buffer = C.Buffer.createVertexBuffer({
      context,
      typedArray: this.prepared.vertices,
      usage:      C.BufferUsage.STATIC_DRAW,
    });
    this.vertex = new C.VertexArray({
      context,
      attributes: [
        { index: 0, vertexBuffer: buffer, componentsPerAttribute: 3, componentDatatype: C.ComponentDatatype.FLOAT, offsetInBytes: 0, strideInBytes: STRIDE * 4 },
        { index: 1, vertexBuffer: buffer, componentsPerAttribute: 4, componentDatatype: C.ComponentDatatype.FLOAT, offsetInBytes: 12, strideInBytes: STRIDE * 4 },
      ],
    });
    this.shader = C.ShaderProgram.fromCache({
      context,
      vertexShaderSource:   VERTEX_SHADER,
      fragmentShaderSource: FRAGMENT_SHADER,
      attributeLocations:   { position: 0, motion: 1 },
    });
    this.command = new C.DrawCommand({
      owner:          this,
      vertexArray:    this.vertex,
      shaderProgram:  this.shader,
      primitiveType:  C.PrimitiveType.LINES,
      modelMatrix:    this.prepared.model,
      boundingVolume: this.prepared.sphere,
      pass:           C.Pass.TRANSLUCENT,
      renderState: C.RenderState.fromCache({
        depthTest: { enabled: true },
        depthMask: false,
        blending:  C.BlendingState.ALPHA_BLEND,
        lineWidth: 1,
      }),
      uniformMap: {
        u_time:    () => this.elapsed,
        u_opacity: () => this.options.opacity,
        u_tail:    () => visibleTailSeconds(this.scene.camera.positionCartographic.height),
      },
    });
    this.prepared.vertices = null;
  }

  update(frameState)
  {
    const now   = performance.now();
    const delta = Math.min((now - this.previous) / 1000, 0.1);
    this.previous = now;
    if (!this.options.paused && !document.hidden)
    {
      this.elapsed += delta * this.options.speed;
    }
    if (!this.show || !frameState.passes.render || document.hidden)
    {
      return;
    }
    if (!this.command)
    {
      this.createCommand(frameState.context);
    }
    const count = adaptiveTrailCount(this.scene.camera.positionCartographic.height,
                                     this.options.density, this.prepared.counts.length);
    this.command.count = this.prepared.counts[count - 1];
    frameState.commandList.push(this.command);
  }

  isDestroyed()
  {
    return this.destroyed;
  }

  destroy()
  {
    this.vertex?.destroy();
    this.shader?.destroy();
    this.prepared  = null;
    this.command   = null;
    this.destroyed = true;
  }
}
