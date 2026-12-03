import { RosbridgeFleet } from "./rosbridge.js?v=orientation-1";

const STORAGE_KEY        = "harbour-rosbridge-settings-v2";
const LEGACY_STORAGE_KEY = "harbour-rosbridge-settings-v1";
const LEGACY_GPS_TOPIC   = "/airsim_node/{vehicle}/global_gps";
const DEFAULT_GPS_TOPIC  = "/fleet/{vehicle}/gps/fix";

export class TelemetryController
{
  constructor(config, callbacks)
  {
    this.config    = config;
    this.callbacks = callbacks;
    this.socket    = null;
    this.ros       = null;
    this.retry     = null;
    this.epoch     = 0;
    this.mode      = "demo";
    this.listeners = new AbortController();
    this.element   = (id) => document.getElementById(id);

    const fallback    = new URL(window.location.href);
    fallback.protocol = location.protocol === "https:" ? "wss:" : "ws:";
    fallback.port     = "9090";
    fallback.pathname = "/";
    fallback.search   = "";
    fallback.hash     = "";
    let saved         = null;
    try
    {
      saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || localStorage.getItem(LEGACY_STORAGE_KEY));
    }
    catch
    {
      // Browser storage is optional; an explicit connection still works.
    }
    const settings         = saved && typeof saved === "object" ? saved : config.rosbridge || {};
    const gpsTopicTemplate = typeof settings.gpsTopicTemplate === "string" ? settings.gpsTopicTemplate.trim() : "";

    this.element("rosbridge-url").value         = settings.url || config.rosbridge?.url || fallback.href;
    this.element("ros-gps-topic").value         = !gpsTopicTemplate || gpsTopicTemplate === LEGACY_GPS_TOPIC
                                                  ? DEFAULT_GPS_TOPIC : gpsTopicTemplate;
    this.element("ros-orientation-frame").value = settings.orientationFrame === "enu" ? "enu" : "cesium-unreal";
    try
    {
      // Migrate old defaults and drop obsolete position settings; keep custom topics and the URL.
      localStorage.setItem(STORAGE_KEY, JSON.stringify({
        url:              this.element("rosbridge-url").value,
        gpsTopicTemplate: this.element("ros-gps-topic").value,
        orientationFrame: this.element("ros-orientation-frame").value,
      }));
      localStorage.removeItem(LEGACY_STORAGE_KEY);
    }
    catch
    {
      // Settings also work when browser storage is disabled.
    }
    if (config.mode === "airsim")
    {
      const option       = document.createElement("option");
      option.value       = "airsim";
      option.textContent = "AirSim · server RPC";
      this.element("telemetry-source").append(option);
    }
    this.element("telemetry-source").addEventListener("change", (event) => this.switchMode(event.target.value),
                                                       { signal: this.listeners.signal });
    this.element("rosbridge-settings").addEventListener("submit", (event) =>
    {
      event.preventDefault();
      this.connectRos();
    }, { signal: this.listeners.signal });
    this.switchMode("demo");
    this.element("telemetry-source").disabled = false;
  }

  clear()
  {
    this.epoch += 1;
    clearTimeout(this.retry);
    this.retry = null;
    this.ros?.stop();
    this.ros = null;
    this.socket?.close();
    this.socket = null;
  }

  switchMode(mode)
  {
    this.clear();
    this.mode                               = mode;
    this.element("telemetry-source").value   = mode;
    this.element("rosbridge-options").hidden = mode !== "rosbridge";
    this.element("rosbridge-options").open   = mode === "rosbridge";
    this.callbacks.onMode(mode);
    this.callbacks.onError(null);
    this.callbacks.onTelemetry({ type: "telemetry", mode, drones: [], error: null });
    if (mode === "rosbridge")
    {
      this.callbacks.onStatus("ROS not connected", "stale");
      this.callbacks.onError("Enter the Rosbridge address, then connect to the published AirSim GPS.");
    }
    else
    {
      this.connectServer(this.epoch);
    }
  }

  connectServer(epoch)
  {
    const scheme = location.protocol === "https:" ? "wss:" : "ws:";
    const query  = this.mode === "demo" ? "?mode=demo" : "";
    const socket = new WebSocket(`${scheme}//${location.host}/ws/telemetry${query}`);
    this.socket  = socket;
    socket.addEventListener("open", () =>
    {
      if (epoch === this.epoch)
      {
        this.callbacks.onStatus("Waiting for telemetry", "");
      }
    });
    socket.addEventListener("message", (event) =>
    {
      if (epoch !== this.epoch)
      {
        return;
      }
      try
      {
        this.callbacks.onTelemetry(JSON.parse(event.data));
        this.callbacks.onError(null);
      }
      catch
      {
        this.callbacks.onError("The telemetry service returned an invalid update.");
      }
    });
    socket.addEventListener("close", () =>
    {
      if (epoch !== this.epoch)
      {
        return;
      }
      this.callbacks.onStatus("Reconnecting", "stale");
      this.callbacks.onError("Telemetry disconnected. Retrying automatically.");
      this.retry = setTimeout(() => this.connectServer(epoch), 2000);
    });
    socket.addEventListener("error", () =>
    {
      if (epoch === this.epoch)
      {
        this.callbacks.onStatus("Connection issue", "stale");
      }
    });
  }

  connectRos()
  {
    if (this.mode !== "rosbridge")
    {
      return;
    }
    try
    {
      const url = new URL(this.element("rosbridge-url").value.trim());
      if (!["ws:", "wss:"].includes(url.protocol) || url.username || url.password || url.hash)
      {
        throw new Error("Use a ws:// or wss:// Rosbridge URL without embedded credentials or a fragment.");
      }
      if (location.protocol === "https:" && url.protocol !== "wss:")
      {
        throw new Error("This HTTPS dashboard requires a secure wss:// Rosbridge connection.");
      }
      const gpsTopicTemplate = this.element("ros-gps-topic").value.trim();
      const orientationFrame = this.element("ros-orientation-frame").value;
      const epoch            = this.epoch + 1;
      const next             = new RosbridgeFleet({
        url: url.href,
        gpsTopicTemplate,
        orientationFrame,
        onTelemetry: (message) =>
        {
          if (epoch === this.epoch)
          {
            this.callbacks.onTelemetry(message);
          }
        },
        onStatus: (text, state) =>
        {
          if (epoch === this.epoch)
          {
            this.callbacks.onStatus(text, state);
          }
        },
      });
      this.clear();
      this.callbacks.onTelemetry({ type: "telemetry", mode: "rosbridge", drones: [], error: null });
      this.callbacks.onError(null);
      this.ros = next;
      this.ros.start();
      this.element("rosbridge-options").open = false;
      try
      {
        localStorage.setItem(STORAGE_KEY, JSON.stringify({ url: url.href, gpsTopicTemplate, orientationFrame }));
      }
      catch
      {
        // Connection must not depend on localStorage availability.
      }
      this.element("rosbridge-connect").textContent = "Apply / reconnect";
    }
    catch (error)
    {
      this.callbacks.onError(error.message);
      this.callbacks.onStatus("Check ROS settings", "stale");
    }
  }

  destroy()
  {
    this.clear();
    this.listeners.abort();
  }
}
