// Run with Node.js: node tests/rosbridge_client.mjs
import assert from "node:assert/strict";
import { RosbridgeFleet } from "../frontend/telemetry/rosbridge.js";

class Clock
{
  constructor()
  {
    this.time = 0;
    this.id   = 0;
    this.jobs = new Map();
  }

  setTimeout(callback, delay)
  {
    const id = ++this.id;
    this.jobs.set(id, { callback, at: this.time + delay, interval: 0 });
    return id;
  }

  setInterval(callback, delay)
  {
    const id = this.setTimeout(callback, delay);
    this.jobs.get(id).interval = delay;
    return id;
  }

  clearTimeout(id)
  {
    this.jobs.delete(id);
  }

  clearInterval(id)
  {
    this.jobs.delete(id);
  }

  advance(milliseconds)
  {
    const end = this.time + milliseconds;
    while (true)
    {
      const next = [...this.jobs.entries()].filter(([, job]) => job.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
      if (!next)
      {
        break;
      }
      const [id, job] = next;
      this.time = job.at;
      if (job.interval)
      {
        job.at += job.interval;
      }
      else
      {
        this.jobs.delete(id);
      }
      job.callback();
    }
    this.time = end;
  }
}

class Socket
{
  static instances = [];

  constructor(url)
  {
    this.url        = url;
    this.readyState = 0;
    this.sent       = [];
    Socket.instances.push(this);
  }

  open()
  {
    this.readyState = 1;
    this.onopen?.();
  }

  send(value)
  {
    this.sent.push(JSON.parse(value));
  }

  close()
  {
    this.readyState = 3;
  }

  message(value)
  {
    this.onmessage?.({ data: JSON.stringify(value) });
  }

  publish(topic, msg, id)
  {
    this.message({ op: "publish", topic, msg, ...(id === undefined ? {} : { id }) });
  }

  serverClose()
  {
    this.readyState = 3;
    this.onclose?.();
  }
}

const vector = (x = 0, y = 0, z = 0) => ({ x, y, z });
const header = (sec = 100, frame = "Drone1/odom") => ({ stamp: { sec, nanosec: 0 }, frame_id: frame });
const info   = (overrides = {}) => ({ name: "Drone1", ros_namespace: "/fleet/Drone1", vehicle_type: "SimpleFlight", generation: 1,
                                    available: true, map_valid: false, error: "", ...overrides });
const state  = (overrides = {}) => ({ header: header(), vehicle_name: "Drone1", generation: 1, source_timestamp_ns: "100000000000",
                                    valid: true, age_s: 0, landed_state: 2, api_control: false, control_mode: "observing",
                                    controller_id: "", height_reference_valid: true, height_above_takeoff_m: 15, error: "", ...overrides });
const odom   = (sec = 100) => ({ header: header(sec), child_frame_id: "Drone1/base_link",
                               pose: { pose: { position: vector(100000, -200000, 9000), orientation: { x: 0, y: 0, z: Math.SQRT1_2, w: Math.SQRT1_2 } } },
                               twist: { twist: { linear: vector(3, 4, 0), angular: vector(0, 0, 0.1) } } });
const gps    = (sec = 1100, overrides = {}) => ({ header: header(sec, "unrelated/GPS/frame"), status: { status: 0, service: 1 },
                                               latitude: 22.3123456789, longitude: 114.1789012345, altitude: -12.375, ...overrides });

function fixture(options = {})
{
  const clock    = new Clock();
  const payloads = [];
  const statuses = [];
  const client   = new RosbridgeFleet({ url: "ws://localhost:9090", WebSocketImpl: Socket, ...options,
                                       now: () => clock.time, timers: clock,
                                       onTelemetry: (value) => payloads.push(value), onStatus: (...value) => statuses.push(value) });
  client.start();
  const socket   = Socket.instances.at(-1);
  const gpsTopic = (options.gpsTopicTemplate ?? "/fleet/{vehicle}/gps/fix").replace("{vehicle}", "Drone1");
  socket.open();
  const registry = (vehicles = [info()], bridge_session = "session-a") => socket.publish("/fleet/registry", { bridge_session, vehicles });
  const motion = (sec = 100, changes = {}) =>
  {
    socket.publish("/fleet/Drone1/odom", odom(sec));
    socket.publish("/fleet/Drone1/state", state({ header: header(sec), source_timestamp_ns: `${sec}000000000`, ...changes }));
  };
  const sample = (sec = 100, stateChanges = {}, gpsChanges = {}) =>
  {
    motion(sec, stateChanges);
    socket.publish(gpsTopic, gps(sec + 1000, gpsChanges));
    clock.advance(100);
  };
  const fix = (sec = 1100, changes = {}) =>
  {
    socket.publish(gpsTopic, gps(sec, changes));
    clock.advance(100);
  };
  return { clock, client, socket, gpsTopic, payloads, statuses, registry, motion, sample, fix,
           latest: () => payloads.at(-1), drone: () => payloads.at(-1).drones[0] };
}

const near = (actual, expected, epsilon = 1e-8) => assert.ok(Math.abs(actual - expected) < epsilon, `${actual} != ${expected}`);

for (const url of ["http://localhost:9090", "ws://name:password@localhost:9090"])
{
  assert.throws(() => new RosbridgeFleet({ url }), RangeError);
}
for (const gpsTopicTemplate of ["/fleet/Drone1/gps/fix", "fleet/{vehicle}/gps/fix", "/{vehicle}/{vehicle}/gps",
                                "/fleet//{vehicle}/gps/fix", "/fleet/{other}/gps/fix", "/fleet/{vehicle}/9gps"])
{
  assert.throws(() => new RosbridgeFleet({ url: "ws://localhost:9090", gpsTopicTemplate }), RangeError);
}
for (const orientationFrame of ["", "ENU", "ned", null, 0, true, {}])
{
  assert.throws(() => new RosbridgeFleet({ url: "ws://localhost:9090", orientationFrame }), RangeError);
}

// Position is exactly the GPS message: no origin, map_valid, odometry position, or TF correction.
{
  const test = fixture();
  assert.deepEqual(test.socket.sent.map((value) => value.topic), ["/fleet/registry"]);
  assert.equal(test.socket.sent[0].qos.durability, "transient_local");
  test.registry();
  assert.equal(test.drone().positionValid, false);
  assert.equal(test.drone().longitude, null);
  assert.equal(test.drone().metadata.namespace, "/fleet/Drone1");
  assert.equal(test.socket.sent.length, 4);
  const subscription = test.socket.sent.find((value) => value.topic === test.gpsTopic);
  assert.equal(subscription.type, "sensor_msgs/msg/NavSatFix");
  assert.equal(subscription.qos.reliability, "best_effort");
  assert.ok(test.socket.sent.every((value) => value.topic !== "/tf"));
  test.motion();
  test.socket.publish("/tf", { transforms: [{ header: header(100, "map"), child_frame_id: "Drone1/odom",
                                            transform: { translation: vector(1000, 2000, 3000), rotation: { x: 0, y: 0, z: 0, w: 1 } } }] });
  test.clock.advance(100);
  assert.equal(test.drone().positionValid, false, "Odometry and TF must never substitute for GPS");
  test.fix();
  assert.equal(test.drone().positionValid, true);
  assert.equal(test.drone().status, "flying");
  assert.equal(test.drone().latitude, gps().latitude);
  assert.equal(test.drone().longitude, gps().longitude);
  assert.equal(test.drone().altitude, gps().altitude, "Negative GPS altitude must remain unchanged");
  near(test.drone().heading, 90);
  near(test.drone().orientation.x, 0);
  near(test.drone().orientation.y, 0);
  near(test.drone().orientation.z, 0);
  near(test.drone().orientation.w, 1);
  near(test.drone().velocity.east, 3);
  near(test.drone().velocity.north, 4);
  near(test.drone().velocity.up, 0);
  near(test.drone().speed, 5);
  assert.deepEqual(test.drone().angularVelocity, { x: 0, y: 0, z: 0.1 });
  assert.equal(test.drone().metadata.heightAboveTakeoff, 15);
  assert.equal(test.drone().metadata.gpsTopic, test.gpsTopic);
  assert.equal(test.drone().metadata.gpsStatus, "Fix reported");
  assert.ok(!("battery" in test.drone()));

  test.socket.publish("/fleet/Drone1/odom", odom(101));
  test.clock.advance(100);
  assert.equal(test.drone().positionValid, true, "New motion sample cannot blink away GPS");
  test.socket.onmessage({ data: "broken JSON" });
  test.socket.message(null);
  test.socket.publish("/unexpected", {});
  test.clock.advance(100);
  assert.equal(test.drone().longitude, gps().longitude);

  test.registry([info({ available: false, error: "RPC unavailable" })]);
  assert.equal(test.drone().status, "unavailable");
  assert.equal(test.drone().positionValid, false);
  assert.equal(test.drone().metadata.error, "RPC unavailable");
  test.registry([]);
  assert.equal(test.latest().drones.length, 0);
  assert.equal(test.socket.sent.filter((value) => value.op === "unsubscribe").length, 3);
  test.client.stop();
  assert.equal(test.clock.jobs.size, 0);
  assert.ok(test.socket.sent.every((value) => ["subscribe", "unsubscribe"].includes(value.op)));
}

// Genuine ENU publishers preserve their original attitude and body-to-world rotation.
{
  const test = fixture({ orientationFrame: "enu" });
  test.registry();
  test.sample();
  near(test.drone().heading, 0);
  near(test.drone().velocity.east, -4);
  near(test.drone().velocity.north, 3);
  near(test.drone().velocity.up, 0);
  near(test.drone().speed, 5);
  near(test.drone().orientation.z, Math.SQRT1_2);
  near(test.drone().orientation.w, Math.SQRT1_2);
  assert.equal(test.drone().latitude, gps().latitude);
  assert.equal(test.drone().longitude, gps().longitude);
  assert.equal(test.drone().altitude, gps().altitude);
  test.client.stop();
}

// Apply the same corrected quaternion to rendering, angles and linear velocity.
// Body-FLU angular rates and direct GPS coordinates do not change frames.
{
  const test    = fixture();
  const sample  = odom();
  const angular = { x: 0.2, y: -0.3, z: 0.4 };
  sample.pose.pose.orientation = { x: 0.2988362387301198, y: -0.06162841671621935,
                                   z: 0.7044160264027586, w: 0.6408563820557885 };
  sample.twist.twist.linear    = vector(8, 0, 0);
  sample.twist.twist.angular   = angular;
  test.registry();
  test.socket.publish("/fleet/Drone1/odom", sample);
  test.socket.publish("/fleet/Drone1/state", state());
  test.fix();
  near(test.drone().heading, 90);
  near(test.drone().roll, 20);
  near(test.drone().pitch, 30);
  near(test.drone().orientation.x, 0.16773125949652062);
  near(test.drone().orientation.y, -0.25488700224417876);
  near(test.drone().orientation.z, 0.044943455527547777);
  near(test.drone().orientation.w, 0.9512512425641977);
  near(test.drone().velocity.east, 8 * Math.cos(Math.PI / 6));
  near(test.drone().velocity.north, 0);
  near(test.drone().velocity.up, 4);
  near(test.drone().speed, 8);
  assert.deepEqual(test.drone().angularVelocity, angular);
  assert.equal(test.drone().latitude, gps().latitude);
  assert.equal(test.drone().longitude, gps().longitude);
  assert.equal(test.drone().altitude, gps().altitude);
  test.client.stop();
}

// GPS uses its own clock and renders without odometry; old motion never fabricates fresh metadata.
{
  const test = fixture();
  test.registry();
  test.fix(600000000, { status: { status: -2 } });
  assert.equal(test.drone().positionValid, true);
  assert.equal(test.drone().status, "GPS only");
  assert.equal(test.drone().metadata.gpsStatus, "Status unreported");
  assert.equal(test.drone().orientation, null);
  assert.equal(test.drone().speed, null);
  test.motion(100);
  test.clock.advance(100);
  assert.equal(test.drone().positionValid, true);
  assert.equal(test.drone().status, "flying");
  test.clock.advance(1600);
  test.fix(600000001);
  assert.equal(test.drone().positionValid, true);
  assert.equal(test.drone().status, "GPS only");
  assert.equal(test.drone().orientation, null);
  assert.equal(test.drone().velocity, null);
  assert.equal(test.drone().metadata.heightAboveTakeoff, null);
  assert.equal(test.drone().metadata.heightReferenceValid, false);
  test.sample(102, { source_timestamp_ns: "100000000000" }, { header: header(600000002) });
  assert.equal(test.drone().positionValid, true);
  assert.equal(test.drone().speed, null, "Repeated source timestamp cannot revive stale motion metadata");
  test.sample(103, { valid: false }, { header: header(600000003) });
  assert.equal(test.drone().positionValid, true);
  assert.equal(test.drone().orientation, null);
  test.sample(104, { age_s: 2 }, { header: header(600000004) });
  assert.equal(test.drone().positionValid, true);
  assert.equal(test.drone().orientation, null);
  test.sample(105, {}, { header: header(600000005) });
  assert.equal(test.drone().status, "flying");
  const broken = odom(106);
  broken.pose.pose.orientation = { x: 0, y: 0, z: 0, w: 0 };
  test.socket.publish("/fleet/Drone1/odom", broken);
  test.socket.publish("/fleet/Drone1/state", state({ header: header(106), source_timestamp_ns: "106000000000" }));
  test.fix(600000006);
  assert.equal(test.drone().positionValid, true);
  assert.equal(test.drone().orientation, null);
  assert.match(test.drone().metadata.error, /invalid attitude or velocity/);
  test.client.stop();
}

// Duplicate or out-of-order GPS cannot refresh location, even when motion continues arriving.
{
  const test = fixture();
  test.registry();
  test.sample();
  test.clock.advance(1000);
  test.sample(101, {}, { header: header(1100) });
  test.clock.advance(500);
  assert.equal(test.drone().positionValid, false);
  assert.equal(test.drone().stale, true);
  assert.ok(test.drone().ageSeconds >= 1.6);
  test.fix(1099);
  assert.equal(test.drone().positionValid, false);
  test.fix(1101);
  assert.equal(test.drone().positionValid, true);
  test.client.stop();
}

// Malformed timestamp handling must not erase duplicate-detection history.
{
  const test = fixture();
  test.registry();
  test.sample();
  test.clock.advance(1000);
  test.fix(1101, { header: header(-1) });
  assert.equal(test.drone().positionValid, false);
  test.fix(1100);
  test.clock.advance(400);
  assert.equal(test.drone().positionValid, false, "An invalid GPS timestamp must not let an old GPS fix become fresh again");
  test.fix(1102);
  assert.equal(test.drone().positionValid, true);
  test.client.stop();
}

// Invalid coordinates and explicit no-fix clear the marker; valid bounds and unknown fix status work.
{
  const test = fixture();
  test.registry();
  let sec = 1100;
  for (const changes of [
    { latitude: NaN }, { longitude: Infinity }, { altitude: null }, { latitude: "22.3" },
    { latitude: 90.001 }, { latitude: -90.001 }, { longitude: 180.001 }, { longitude: -180.001 },
    { status: { status: -1 } }, { status: { status: 3 } }, { status: {} }, { header: header(-1) },
  ])
  {
    test.fix(++sec);
    assert.equal(test.drone().positionValid, true);
    test.fix(++sec, changes);
    assert.equal(test.drone().positionValid, false);
    assert.equal(test.drone().latitude, null);
    assert.equal(test.drone().altitude, null);
  }
  test.fix(++sec, { status: { status: -1 } });
  assert.match(test.drone().metadata.error, /no fix/);
  for (const status of [-2, 0, 1, 2])
  {
    test.fix(++sec, { latitude: 90, longitude: -180, altitude: -100, status: { status } });
    assert.equal(test.drone().positionValid, true);
    assert.equal(test.drone().latitude, 90);
    assert.equal(test.drone().longitude, -180);
    assert.equal(test.drone().altitude, -100);
  }
  test.client.stop();
}

// Identity changes clear GPS and motion caches and replace all three vehicle subscriptions.
{
  const test = fixture();
  test.registry();
  test.sample();
  const oldId = test.socket.sent.find((message) => message.topic === test.gpsTopic).id;
  test.registry([info({ generation: 2 })]);
  assert.equal(test.drone().positionValid, false);
  assert.equal(test.socket.sent.filter((message) => message.op === "unsubscribe").length, 3);
  test.socket.publish(test.gpsTopic, gps(1200), oldId);
  test.motion(101, { generation: 2 });
  test.clock.advance(100);
  assert.equal(test.drone().positionValid, false, "Old-generation GPS must not be reused");
  test.fix(1201);
  assert.equal(test.drone().positionValid, true);
  test.registry([info()], "session-b");
  assert.equal(test.drone().positionValid, false);
  assert.equal(test.drone().metadata.bridgeSession, "session-b");
  test.sample(102);
  assert.equal(test.drone().positionValid, true);
  test.client.stop();
}

// Custom topic expansion preserves exact vehicle case; unknown topics cannot supply positions.
{
  const test = fixture({ gpsTopicTemplate: "/simulator/{vehicle}/gps/fix" });
  test.registry();
  assert.equal(test.gpsTopic, "/simulator/Drone1/gps/fix");
  assert.ok(test.socket.sent.some((message) => message.topic === test.gpsTopic));
  test.socket.publish("/fleet/Drone1/gps/fix", gps());
  test.socket.publish("/simulator/drone1/gps/fix", gps());
  test.clock.advance(100);
  assert.equal(test.drone().positionValid, false);
  test.fix();
  assert.equal(test.drone().positionValid, true);
  test.clock.advance(4600);
  test.fix(1101);
  assert.equal(test.drone().positionValid, false, "Fresh GPS must not revive an expired fleet identity");
  assert.ok(test.statuses.some(([text]) => /registry is stale/.test(text)));
  test.registry();
  assert.equal(test.drone().positionValid, true);
  test.client.stop();
}

// Bound discovery, ignore invalid namespaces, and do not let unknown vehicles subscribe themselves.
{
  const test = fixture();
  test.registry([info({ ros_namespace: "/other/Drone1" }), info({ name: "../escape" })]);
  assert.equal(test.latest().drones.length, 0);
  assert.equal(test.socket.sent.length, 1);
  test.registry(Array.from({ length: 120 }, (_, index) => info({ name: `Drone${index}`, ros_namespace: `/fleet/Drone${index}` })));
  assert.equal(test.latest().drones.length, 100);
  assert.equal(test.socket.sent.filter((value) => value.op === "subscribe").length, 301);
  assert.match(test.latest().error, /first 100 of 120 registry entries/);
  test.socket.publish("/fleet/registry", {
    bridge_session: "session-a",
    vehicles: Array.from({ length: 101 }, (_, index) => info({ name: `Drone${index}`, ros_namespace: `/fleet/Drone${index}` })),
    error: "Discovery degraded",
  });
  assert.match(test.latest().error, /Discovery degraded/);
  assert.match(test.latest().error, /first 100 of 101 registry entries/);
  test.registry([]);
  assert.equal(test.latest().error, null);
  test.client.stop();
}

// Disconnect removes live markers. Reconnect and stopping invalidate old socket callbacks.
{
  const test = fixture();
  test.registry();
  test.sample();
  const staleCallback = test.socket.onmessage;
  test.socket.serverClose();
  assert.equal(test.latest().drones.length, 0);
  test.clock.advance(500);
  const replacement = Socket.instances.at(-1);
  assert.notEqual(replacement, test.socket);
  replacement.open();
  assert.deepEqual(replacement.sent.map((value) => value.topic), ["/fleet/registry"]);
  staleCallback({ data: JSON.stringify({ op: "publish", topic: "/fleet/registry", msg: { bridge_session: "old", vehicles: [info()] } }) });
  assert.equal(test.latest().drones.length, 0);
  replacement.publish("/fleet/registry", { bridge_session: "new", vehicles: [info()] });
  assert.equal(test.latest().drones.length, 1);
  const lateCallback = replacement.onmessage;
  test.client.stop();
  assert.equal(test.latest().drones.length, 0);
  lateCallback({ data: JSON.stringify({ op: "publish", topic: "/fleet/registry", msg: { bridge_session: "late", vehicles: [info()] } }) });
  test.clock.advance(60000);
  assert.equal(test.latest().drones.length, 0);
  assert.equal(test.clock.jobs.size, 0);
  assert.equal(replacement.readyState, 3);
}

console.log("Rosbridge client checks passed: direct GPS without corrections, world-frame orientation correction, ENU bypass, body-FLU angular rates, independent GPS freshness, GPS-only display, motion metadata, invalid fixes, identity changes, custom topics, bounded read-only subscriptions and reconnect cleanup.");
