import { orientationAngles, rotateVector } from "./math.js";
import { ROS_ORIENTATION_FRAMES, rosOrientationToEnu } from "./frames.js";

const MAX_FLEET     = 100;
const EMIT_INTERVAL = 100;
const COLORS        = ["#63d5ff", "#ffca68", "#8be5a4", "#c5a0ff", "#ff95aa", "#7ce4d7"];
const SENSOR_QOS    = {
  history:     "keep_last",
  depth:       1,
  reliability: "best_effort",
  durability:  "volatile",
};
const REGISTRY_QOS = {
  history:     "keep_last",
  depth:       1,
  reliability: "reliable",
  durability:  "transient_local",
};

function generation(value)
{
  if (typeof value === "number" && Number.isSafeInteger(value) && value >= 0)
  {
    return String(value);
  }
  if (typeof value === "string" && /^\d{1,20}$/.test(value))
  {
    return BigInt(value).toString();
  }
  return null;
}

function stamp(header)
{
  const value = header?.stamp;
  if (!Number.isSafeInteger(value?.sec) || value.sec < 0 ||
      !Number.isInteger(value?.nanosec) || value.nanosec < 0 || value.nanosec >= 1e9)
  {
    return null;
  }
  return `${value.sec}:${String(value.nanosec).padStart(9, "0")}`;
}

function compareStamp(left, right)
{
  if (!left || !right)
  {
    return 0;
  }
  const [leftSeconds, leftNanos]   = left.split(":").map(Number);
  const [rightSeconds, rightNanos] = right.split(":").map(Number);
  return leftSeconds - rightSeconds || leftNanos - rightNanos;
}

function finiteVector(value)
{
  return value && [value.x, value.y, value.z].every(Number.isFinite);
}

function safeText(value)
{
  return typeof value === "string" ? value.slice(0, 500) : "";
}

function sourceToken(value)
{
  if (typeof value === "string" && /^\d{1,20}$/.test(value) && BigInt(value) > 0n)
  {
    return value;
  }
  if (typeof value === "number" && Number.isInteger(value) && value > 0)
  {
    return String(value);
  }
  return null;
}

/** Read-only JSON rosbridge adapter for drone_wrapper's fleet interface. */
export class RosbridgeFleet
{
  constructor({ url, gpsTopicTemplate = "/fleet/{vehicle}/gps/fix", orientationFrame = "cesium-unreal",
                onTelemetry, onStatus, WebSocketImpl = globalThis.WebSocket,
                staleAfterMs = 1500, now = () => performance.now(), timers = globalThis })
  {
    const parsed = new URL(url);
    if (!["ws:", "wss:"].includes(parsed.protocol) || parsed.username || parsed.password)
    {
      throw new RangeError("Rosbridge URL must use ws:// or wss:// without credentials.");
    }
    if (typeof gpsTopicTemplate !== "string" || gpsTopicTemplate.split("{vehicle}").length !== 2 ||
        !/^\/[A-Za-z0-9_/{\}]+$/.test(gpsTopicTemplate) || gpsTopicTemplate.includes("//") ||
        !/^\/(?:[A-Za-z_][A-Za-z0-9_]*\/)*[A-Za-z_][A-Za-z0-9_]*$/.test(gpsTopicTemplate.replace("{vehicle}", "Drone1")))
    {
      throw new RangeError("GPS topic must be an absolute ROS topic containing {vehicle} exactly once.");
    }
    if (!Number.isFinite(staleAfterMs) || staleAfterMs < 200)
    {
      throw new RangeError("Invalid telemetry timeout.");
    }
    if (!ROS_ORIENTATION_FRAMES.includes(orientationFrame))
    {
      throw new RangeError("Attitude frame must be cesium-unreal or enu.");
    }

    this.gpsTopicTemplate  = gpsTopicTemplate;
    this.orientationFrame = orientationFrame;

    this.url           = parsed.href;
    this.onTelemetry   = onTelemetry ?? (() => {});
    this.onStatus      = onStatus ?? (() => {});
    this.WebSocketImpl = WebSocketImpl;
    this.staleAfterMs  = staleAfterMs;
    this.now           = now;
    this.timers        = timers;
    this.running       = false;
    this.socket        = null;
    this.records       = new Map();
    this.subscriptions = new Map();
    this.session       = null;
    this.sequence      = 0;
    this.connection    = 0;
    this.reconnectWait = 500;
    this.reconnectTask = null;
    this.connectTask   = null;
    this.heartbeat     = null;
    this.registryAt    = null;
    this.lastEmit      = -Infinity;
    this.lastStatus    = "";
    this.error         = null;
  }

  start()
  {
    if (this.running)
    {
      return;
    }
    this.running   = true;
    this.heartbeat = this.timers.setInterval(() => this.emit(), EMIT_INTERVAL);
    this.connect();
  }

  stop()
  {
    this.running = false;
    ++this.connection;
    this.timers.clearTimeout(this.reconnectTask);
    this.timers.clearTimeout(this.connectTask);
    this.timers.clearInterval(this.heartbeat);
    this.reconnectTask = null;
    this.connectTask   = null;
    this.heartbeat     = null;
    for (const topic of [...this.subscriptions.keys()])
    {
      this.unsubscribe(topic);
    }
    const socket = this.socket;
    this.socket  = null;
    if (socket)
    {
      socket.onopen = socket.onmessage = socket.onclose = socket.onerror = null;
      socket.close();
    }
    this.clearFleet();
    this.error = null;
    this.status("Rosbridge stopped", "disconnected");
    this.emit(true);
  }

  connect()
  {
    if (!this.running)
    {
      return;
    }
    const connection = ++this.connection;
    this.status("Connecting to Rosbridge…", "disconnected");
    let socket;
    try
    {
      socket      = new this.WebSocketImpl(this.url);
      this.socket = socket;
    }
    catch (error)
    {
      this.disconnect(connection, `Rosbridge connection failed: ${error.message}`);
      return;
    }
    const current = () => this.running && connection === this.connection && socket === this.socket;

    this.connectTask = this.timers.setTimeout(() =>
    {
      if (current())
      {
        this.disconnect(connection, "Rosbridge connection timed out");
      }
    }, 8000);
    socket.onopen = () =>
    {
      if (!current())
      {
        return;
      }
      this.timers.clearTimeout(this.connectTask);
      this.connectTask = null;
      this.error       = null;
      this.subscribe("/fleet/registry", "drone_interfaces/msg/Registry", REGISTRY_QOS);
      this.status("Rosbridge connected · waiting for fleet registry", "connected");
      this.emit(true);
    };
    socket.onmessage = (event) =>
    {
      if (!current() || typeof event.data !== "string" || event.data.length > 4 * 1024 * 1024)
      {
        return;
      }
      try
      {
        const message = JSON.parse(event.data);
        this.receive(message);
      }
      catch
      {
        // A malformed frame must not interrupt the map or revive an old measurement.
      }
    };
    socket.onerror = () =>
    {
      if (current())
      {
        this.disconnect(connection, "Rosbridge connection failed");
      }
    };
    socket.onclose = () =>
    {
      if (current())
      {
        this.disconnect(connection, "Rosbridge disconnected");
      }
    };
  }

  disconnect(connection, reason)
  {
    if (!this.running || connection !== this.connection)
    {
      return;
    }
    ++this.connection;
    this.timers.clearTimeout(this.connectTask);
    this.connectTask = null;

    const socket = this.socket;
    this.socket  = null;
    if (socket)
    {
      socket.onopen = socket.onmessage = socket.onclose = socket.onerror = null;
      socket.close();
    }
    this.clearFleet();
    this.error = reason;
    this.status(`${reason} · retrying`, "disconnected");
    this.emit(true);
    this.reconnectTask = this.timers.setTimeout(() =>
    {
      this.reconnectTask = null;
      this.connect();
    }, this.reconnectWait);
    this.reconnectWait = Math.min(15000, this.reconnectWait * 2);
  }

  clearFleet()
  {
    this.records.clear();
    this.subscriptions.clear();
    this.session    = null;
    this.registryAt = null;
  }

  subscribe(topic, type, qos = SENSOR_QOS, throttle = 50)
  {
    if (this.subscriptions.has(topic))
    {
      return;
    }
    const id = `fleet-${this.connection}-${++this.sequence}`;
    this.subscriptions.set(topic, id);
    this.send({
      op: "subscribe",
      id,
      topic,
      type,
      throttle_rate: throttle,
      queue_length:  1,
      compression:   "none",
      qos,
    });
  }

  unsubscribe(topic)
  {
    const id = this.subscriptions.get(topic);
    if (!id)
    {
      return;
    }
    this.send({ op: "unsubscribe", id, topic });
    this.subscriptions.delete(topic);
  }

  send(message)
  {
    if (this.socket?.readyState !== 1)
    {
      return;
    }
    // This adapter has no publish, service or action path.
    if (message.op !== "subscribe" && message.op !== "unsubscribe")
    {
      throw new Error("Read-only ROS adapter");
    }
    this.socket.send(JSON.stringify(message));
  }

  receive(message)
  {
    if (!message || typeof message !== "object")
    {
      return;
    }
    if (message.op === "status" && message.level === "error")
    {
      this.error = `Rosbridge: ${safeText(message.msg) || "subscription error"}`;
      this.status(this.error, "stale");
      this.emit(true);
      return;
    }
    if (message.op !== "publish" || !message.msg || typeof message.msg !== "object")
    {
      return;
    }
    const id = this.subscriptions.get(message.topic);
    if (!id || (message.id !== undefined && message.id !== id))
    {
      return;
    }
    if (message.topic === "/fleet/registry")
    {
      this.registry(message.msg);
    }
    else
    {
      for (const record of this.records.values())
      {
        if (message.topic === `${record.info.ros_namespace}/state`)
        {
          this.state(record, message.msg);
        }
        if (message.topic === record.gpsTopic)
        {
          this.gps(record, message.msg);
        }
        if (message.topic === `${record.info.ros_namespace}/odom`)
        {
          this.odometry(record, message.msg);
        }
      }
    }
    this.emit();
  }

  registry(message)
  {
    if (!Array.isArray(message.vehicles) || typeof message.bridge_session !== "string" ||
        !message.bridge_session.length || message.bridge_session.length > 200)
    {
      return;
    }
    if (this.session !== message.bridge_session)
    {
      for (const record of this.records.values())
      {
        this.remove(record);
      }
      this.records.clear();
      this.session = message.bridge_session;
    }
    const seen = new Set();
    for (const info of message.vehicles.slice(0, MAX_FLEET))
    {
      if (!info || !/^[A-Za-z][A-Za-z0-9_]{0,63}$/.test(info.name) ||
          info.ros_namespace !== `/fleet/${info.name}` || generation(info.generation) === null || seen.has(info.name))
      {
        continue;
      }
      seen.add(info.name);
      let record = this.records.get(info.name);
      if (record && generation(record.info.generation) !== generation(info.generation))
      {
        this.remove(record);
        this.records.delete(info.name);
        record = null;
      }
      if (!record)
      {
        record = {
          info,
          state:           null,
          odom:            null,
          sample:          null,
          gps:             null,
          gpsError:        "",
          gpsTopic:        this.gpsTopicTemplate.replace("{vehicle}", info.name),
          source:          null,
          sourceAt:        null,
        };
        this.records.set(info.name, record);
        this.subscribe(`${info.ros_namespace}/state`, "drone_interfaces/msg/State");
        this.subscribe(`${info.ros_namespace}/odom`, "nav_msgs/msg/Odometry");
        this.subscribe(record.gpsTopic, "sensor_msgs/msg/NavSatFix");
      }
      record.info = info;
    }
    for (const [name, record] of this.records)
    {
      if (!seen.has(name))
      {
        this.remove(record);
        this.records.delete(name);
      }
    }
    const registryError = safeText(message.error);
    const limitError    = message.vehicles.length > MAX_FLEET
      ? `Fleet limit: showing the first ${MAX_FLEET} of ${message.vehicles.length} registry entries.`
      : "";

    this.registryAt    = this.now();
    this.reconnectWait = 500;
    this.error         = [registryError, limitError].filter(Boolean).join("; ") || null;
    this.emit(true);
  }

  remove(record)
  {
    this.unsubscribe(`${record.info.ros_namespace}/state`);
    this.unsubscribe(`${record.info.ros_namespace}/odom`);
    this.unsubscribe(record.gpsTopic);
  }

  state(record, message)
  {
    const currentStamp = stamp(message.header);
    const token        = sourceToken(message.source_timestamp_ns);
    if (message.vehicle_name !== record.info.name || generation(message.generation) !== generation(record.info.generation) ||
        message.header?.frame_id !== `${record.info.name}/odom` || !currentStamp)
    {
      return;
    }
    if (record.state && compareStamp(currentStamp, record.state.stamp) < 0)
    {
      return;
    }
    const now = this.now();
    const age = Number.isFinite(message.age_s) && message.age_s >= 0 ? message.age_s * 1000 : Infinity;
    if (!token || token !== record.source)
    {
      record.source   = token;
      record.sourceAt = token ? now - age : -Infinity;
    }
    else
    {
      record.sourceAt = Math.min(record.sourceAt, now - age);
    }
    record.state = { value: message, stamp: currentStamp, at: now, age };
    this.matchSample(record);
  }

  odometry(record, message)
  {
    const currentStamp = stamp(message.header);
    if (!currentStamp || message.header?.frame_id !== `${record.info.name}/odom` ||
        message.child_frame_id !== `${record.info.name}/base_link`)
    {
      return;
    }
    if (record.odom && compareStamp(currentStamp, record.odom.stamp) <= 0)
    {
      return;
    }
    record.odom = { value: message, stamp: currentStamp, at: this.now() };
    this.matchSample(record);
  }

  matchSample(record)
  {
    if (record.state && record.odom && record.state.stamp === record.odom.stamp)
    {
      record.sample = { state: record.state, odom: record.odom };
    }
  }

  gps(record, message)
  {
    const currentStamp = stamp(message.header);
    if (!currentStamp)
    {
      // Keep the last stamp and its age so a replay cannot recover freshness.
      if (record.gps)
      {
        record.gps = { ...record.gps, value: null };
      }
      record.gpsError = "GPS message has an invalid timestamp";
      return;
    }
    if (record.gps && compareStamp(currentStamp, record.gps.stamp) < 0)
    {
      return;
    }
    const status = message.status?.status;
    const valid  = [message.latitude, message.longitude, message.altitude].every(Number.isFinite) &&
                   Math.abs(message.latitude) <= 90 && Math.abs(message.longitude) <= 180 &&
                   Number.isInteger(status) && [-2, 0, 1, 2].includes(status);
    if (!valid)
    {
      record.gpsError = status === -1 ? "AirSim GPS reports no fix" : "Invalid coordinates or status in AirSim GPS";
      record.gps = { stamp: currentStamp, at: record.gps?.at ?? this.now(), value: null, status };
      return;
    }
    // GPS uses the AirSim clock, not the custom fleet wrapper's ROS receive
    // clock. Track its own advancing stamp; duplicate packets cannot refresh it.
    if (record.gps && compareStamp(currentStamp, record.gps.stamp) === 0)
    {
      return;
    }
    record.gpsError = "";
    record.gps = {
      stamp: currentStamp,
      at:    this.now(),
      status,
      value: { latitude: message.latitude, longitude: message.longitude, altitude: message.altitude },
    };
  }

  normalize(record, now, registryStale)
  {
    const info         = record.info;
    const state        = record.state?.value;
    const gpsAgeMs     = record.gps ? now - record.gps.at : Infinity;
    const telemetryAge = Math.max(record.sourceAt === null ? Infinity : now - record.sourceAt,
                                  record.sample ? now - record.sample.odom.at : Infinity);
    const telemetryFresh = state?.valid === true && telemetryAge <= this.staleAfterMs;
    const stale          = registryStale || gpsAgeMs > this.staleAfterMs;
    const result = {
      id:              info.name,
      name:            info.name,
      longitude:       null,
      latitude:        null,
      altitude:        null,
      speed:           null,
      heading:         null,
      roll:            null,
      pitch:           null,
      orientation:     null,
      velocity:        null,
      angularVelocity: null,
      status:          info.available !== true ? "unavailable" : !record.gps ? "waiting for GPS" :
                       !record.gps.value ? "invalid GPS" : stale ? "stale GPS" : "GPS only",
      color:           COLORS[[...info.name].reduce((sum, letter) => sum + letter.charCodeAt(0), 0) % COLORS.length],
      ageSeconds:      Number.isFinite(gpsAgeMs) ? Math.max(0, gpsAgeMs / 1000) : null,
      positionValid:   false,
      stale,
      metadata: {
        namespace:     info.ros_namespace,
        vehicleType:   safeText(info.vehicle_type),
        generation:    generation(info.generation),
        bridgeSession: this.session,
        controlMode:   safeText(state?.control_mode),
        controllerId:  safeText(state?.controller_id),
        apiControl:    typeof state?.api_control === "boolean" ? state.api_control : null,
        gpsTopic:      record.gpsTopic,
        gpsStatus:     record.gps?.status === -2 ? "Status unreported" : record.gps?.status === -1 ? "No fix" :
                       [0, 1, 2].includes(record.gps?.status) ? "Fix reported" : "Waiting",

        heightAboveTakeoff:   telemetryFresh && state?.height_reference_valid === true && Number.isFinite(state.height_above_takeoff_m) ? state.height_above_takeoff_m : null,
        heightReferenceValid: info.available === true && telemetryFresh && state?.height_reference_valid === true,
        error:               safeText(state?.error) || safeText(info.error),
      },
    };
    if (info.available !== true || !record.gps?.value || stale)
    {
      result.metadata.error = info.available !== true ? result.metadata.error || "Vehicle unavailable" :
                              registryStale ? "Fleet registry is stale" : record.gpsError ||
                              (!record.gps ? `Waiting for AirSim GPS on ${record.gpsTopic}` : "AirSim GPS is stale");
      return result;
    }

    // These are already geographic coordinates corrected by the simulator.
    // Never add odometry, TF translations, an origin, or a height offset.
    Object.assign(result, record.gps.value, { positionValid: true });
    if (!telemetryFresh)
    {
      result.metadata.error ||= "GPS received; waiting for fresh attitude and velocity";
      return result;
    }
    try
    {
      const odom        = record.sample.odom.value;
      const orientation = rosOrientationToEnu(odom.pose?.pose?.orientation, this.orientationFrame);
      const velocity    = rotateVector(orientation, odom.twist?.twist?.linear);
      const angular     = odom.twist?.twist?.angular;
      if (!finiteVector(angular))
      {
        throw new RangeError("Invalid angular velocity");
      }
      Object.assign(result, orientationAngles(orientation), {
        orientation,
        velocity:        { east: velocity.x, north: velocity.y, up: velocity.z },
        angularVelocity: { x: angular.x, y: angular.y, z: angular.z },
        speed:           Math.hypot(velocity.x, velocity.y, velocity.z),
        status:          state.landed_state === 1 ? "landed" : state.landed_state === 2 ? "flying" : "observing",
      });
    }
    catch
    {
      result.metadata.error = "GPS received; invalid attitude or velocity in ROS odometry";
    }
    return result;
  }

  status(text, state)
  {
    const key = `${state}:${text}`;
    if (key === this.lastStatus)
    {
      return;
    }
    this.lastStatus = key;
    this.onStatus(text, state);
  }

  emit(force = false)
  {
    const now = this.now();
    if (!force && now - this.lastEmit < EMIT_INTERVAL)
    {
      return;
    }
    this.lastEmit = now;
    const connected     = this.socket?.readyState === 1;
    const registryStale = this.registryAt === null || now - this.registryAt > Math.max(3500, this.staleAfterMs * 3);
    const drones        = [...this.records.values()].map((record) => this.normalize(record, now, registryStale));
    if (connected)
    {
      const fresh = drones.filter((drone) => drone.positionValid).length;
      if (this.error)
      {
        this.status(this.error, "stale");
      }
      else if (this.registryAt === null)
      {
        this.status("Rosbridge connected · waiting for fleet registry", "connected");
      }
      else if (registryStale)
      {
        this.status("Fleet registry is stale", "stale");
      }
      else
      {
        this.status(`${fresh}/${drones.length} drones have live map positions`, drones.length && !fresh ? "stale" : "connected");
      }
    }
    this.onTelemetry({
      type:      "telemetry",
      mode:      "rosbridge",
      timestamp: new Date().toISOString(),
      drones,
      error: this.error,
    });
  }
}
