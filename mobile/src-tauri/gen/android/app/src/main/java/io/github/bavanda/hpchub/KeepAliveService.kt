package io.github.bavanda.hpchub

import android.app.Activity
import android.app.AlarmManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.ActivityNotFoundException
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.os.Build
import android.net.Uri
import android.os.IBinder
import android.os.PowerManager
import android.os.SystemClock
import android.util.Log
import android.provider.Settings
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import app.tauri.annotation.Command
import app.tauri.annotation.InvokeArg
import app.tauri.annotation.TauriPlugin
import app.tauri.plugin.Channel
import app.tauri.plugin.Invoke
import app.tauri.plugin.JSObject
import app.tauri.plugin.Plugin

private const val CHANNEL = "connections"
private const val ID = 1
private const val EXTRA_TEXT = "text"
private const val ACTION_DISCONNECT = "io.github.bavanda.hpchub.DISCONNECT"
private const val ACTION_HEARTBEAT = "io.github.bavanda.hpchub.HEARTBEAT"
private const val HEARTBEAT_INTERVAL_MS = 150_000L // 2.5 min: keeps carrier/Wi-Fi NAT and VPN tunnels alive in Doze
private const val HEARTBEAT_WAKE_MS = 5_000L // brief partial wake lock per pulse (auto-released)

/** Keeps the app (and so its SSH connections, the backend and the VPN tunnels it runs) going while you use other
 *  apps or the screen is off, shown as a quiet "Connected to Wulver" notification with Disconnect. It runs only while
 *  a cluster is connected (mobile/src/parts/watchPhone.ts starts and stops it). While running, an AlarmManager pulse
 *  every 2.5 minutes briefly wakes the CPU (5 s max partial wake lock) to send a single SSH keepalive packet so
 *  carrier/Wi-Fi NAT mappings and VPN tunnels don't expire while the phone's monotonic clock is suspended in Doze.
 *  Type specialUse: dataSync stops after 6 hours a day (Android 15), and the others don't fit an SSH session; see
 *  docs/design/android.md, "Staying connected". */
class KeepAliveService : Service() {
  private val heartbeatReceiver = object : BroadcastReceiver() {
    override fun onReceive(context: Context?, intent: Intent?) {
      if (!running) return
      val power = getSystemService(PowerManager::class.java)
      val lock = power?.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "hpchub:heartbeat")
      try {
        lock?.acquire(HEARTBEAT_WAKE_MS)
        KeepAlivePlugin.heartbeat()
      } catch (e: RuntimeException) {
        Log.w("hpc-hub", "Heartbeat failed: ${e.message}")
      }
      scheduleHeartbeat()
    }
  }

  override fun onCreate() {
    super.onCreate()
    ContextCompat.registerReceiver(
      this,
      heartbeatReceiver,
      IntentFilter(ACTION_HEARTBEAT),
      ContextCompat.RECEIVER_NOT_EXPORTED,
    )
  }

  override fun onBind(intent: Intent?): IBinder? = null

  override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
    if (intent?.action == ACTION_DISCONNECT) { // the notification's Disconnect: the app disconnects, then stops this
      if (!KeepAlivePlugin.disconnectAll()) stopSelf() // no app page to do it (it was closed): just stop
      return START_NOT_STICKY
    }
    val text = pendingText ?: intent?.getStringExtra(EXTRA_TEXT)
    val notification = build(this, text)
    val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE)
      ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE else 0
    ServiceCompat.startForeground(this, ID, notification, type)
    starting = false
    running = true
    scheduleHeartbeat()
    return START_NOT_STICKY // after Android kills the app, the next start reconnects anyway
  }

  private fun heartbeatPendingIntent(): PendingIntent =
    PendingIntent.getBroadcast(
      this,
      2,
      Intent(ACTION_HEARTBEAT).setPackage(packageName),
      PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
    )

  private fun scheduleHeartbeat() {
    val alarms = getSystemService(AlarmManager::class.java) ?: return
    val triggerAt = SystemClock.elapsedRealtime() + HEARTBEAT_INTERVAL_MS
    val pi = heartbeatPendingIntent()
    try {
      if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
        alarms.setAndAllowWhileIdle(AlarmManager.ELAPSED_REALTIME_WAKEUP, triggerAt, pi)
      } else {
        alarms.set(AlarmManager.ELAPSED_REALTIME_WAKEUP, triggerAt, pi)
      }
    } catch (e: RuntimeException) {
      Log.w("hpc-hub", "Could not schedule heartbeat alarm: ${e.message}")
    }
  }

  private fun cancelHeartbeat() {
    val alarms = getSystemService(AlarmManager::class.java) ?: return
    alarms.cancel(heartbeatPendingIntent())
  }

  override fun onDestroy() {
    running = false
    starting = false
    cancelHeartbeat()
    try {
      unregisterReceiver(heartbeatReceiver)
    } catch (_: IllegalArgumentException) {
    }
    super.onDestroy()
  }

  override fun onTaskRemoved(rootIntent: Intent?) { // swiped away from recents: you closed HPC Hub, so stop
    stopSelf()
  }

  companion object {
    @Volatile var running = false
    @Volatile var starting = false
    @Volatile var pendingText: String? = null

    fun build(context: Context, text: String?): Notification {
      val manager = context.getSystemService(NotificationManager::class.java)
      if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
        manager.createNotificationChannel(
          NotificationChannel(CHANNEL, "Connections", NotificationManager.IMPORTANCE_LOW).apply {
            description = "Shown while HPC Hub stays connected in the background"
            setShowBadge(false)
          })
      }
      val open = PendingIntent.getActivity(context, 0, Intent(context, MainActivity::class.java)
        .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP), PendingIntent.FLAG_IMMUTABLE)
      val disconnect = PendingIntent.getService(context, 1, Intent(context, KeepAliveService::class.java)
        .setAction(ACTION_DISCONNECT), PendingIntent.FLAG_IMMUTABLE)
      return NotificationCompat.Builder(context, CHANNEL)
        .setSmallIcon(R.drawable.ic_stat_connected)
        .setContentTitle(text ?: "Staying connected")
        .setContentText("Tap to open HPC Hub.")
        .setContentIntent(open)
        .addAction(0, "Disconnect", disconnect)
        .setOngoing(true)
        .setSilent(true)
        .setShowWhen(false)
        .setPriority(NotificationCompat.PRIORITY_LOW)
        .setCategory(NotificationCompat.CATEGORY_SERVICE)
        .build()
    }

    /** New words on the notification that is already up ("Connected to Wulver and Yale"), without starting the
     *  service again, which Android may refuse while HPC Hub is in the background. */
    fun update(context: Context, text: String?) {
      context.getSystemService(NotificationManager::class.java).notify(ID, build(context, text))
    }
  }
}

@InvokeArg
class KeepAliveArgs {
  var on: Boolean = false
  var text: String? = null // "Connected to Wulver (NJIT)"
}

@InvokeArg
class KeepAliveListenArgs {
  lateinit var channel: Channel
}

/** The stay-connected service, the battery question, and what the page hears about: the phone's network (Android's
 *  network callback, not polling) and the notification's Disconnect. */
@TauriPlugin
class KeepAlivePlugin(private val activity: Activity) : Plugin(activity) {
  private var channel: Channel? = null
  private var callback: ConnectivityManager.NetworkCallback? = null

  init {
    current = this
  }

  @Command
  fun set(invoke: Invoke) {
    val args = invoke.parseArgs(KeepAliveArgs::class.java)
    val intent = Intent(activity, KeepAliveService::class.java)
    try {
      if (!args.on) {
        KeepAliveService.starting = false
        KeepAliveService.pendingText = null
        activity.stopService(intent)
      } else if (KeepAliveService.running) {
        KeepAliveService.pendingText = args.text
        KeepAliveService.update(activity, args.text)
      } else if (KeepAliveService.starting) {
        // Already starting: avoid a duplicate startForegroundService (which Android 12+ refuses if the user just
        // switched to Duo Mobile); onStartCommand picks up pendingText.
        KeepAliveService.pendingText = args.text
      } else {
        KeepAliveService.starting = true
        KeepAliveService.pendingText = args.text
        ContextCompat.startForegroundService(activity, intent.putExtra(EXTRA_TEXT, args.text))
      }
      invoke.resolve()
    } catch (e: Exception) { // Android refuses to start it from the background
      KeepAliveService.starting = false
      invoke.reject("Android didn't let HPC Hub stay connected: ${e.message}")
    }
  }

  /** Where the events go: {kind: "network", network: "<id>" or "" (none), type: wifi | cellular | other | none},
   *  first the network there is now, then each time the default one changes; {kind: "disconnect"}. */
  @Command
  fun listen(invoke: Invoke) {
    channel = invoke.parseArgs(KeepAliveListenArgs::class.java).channel
    watchNetwork()
    invoke.resolve()
  }

  private fun watchNetwork() {
    if (callback != null) return
    val connectivity = activity.applicationContext.getSystemService(ConnectivityManager::class.java) ?: return
    val watch = object : ConnectivityManager.NetworkCallback() {
      private var now: Network? = null

      override fun onAvailable(network: Network) { // a new default network (first: the one there is)
        if (network == now) return
        now = network
        send(network, connectivity.getNetworkCapabilities(network))
      }

      override fun onLost(network: Network) { // the default network went, and no other took its place yet
        if (network != now) return
        now = null
        send(null, null)
      }
    }
    try {
      connectivity.registerDefaultNetworkCallback(watch)
      callback = watch
    } catch (e: RuntimeException) { // no permission, or too many callbacks: the health check still notices drops
      Log.w("hpc-hub", "No network callback: ${e.message}")
    }
  }

  private fun send(network: Network?, caps: NetworkCapabilities?) {
    val event = JSObject()
    event.put("kind", "network")
    event.put("network", network?.networkHandle?.toString() ?: "")
    event.put("type", when {
      network == null -> "none"
      caps?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true -> "wifi"
      caps?.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) == true -> "cellular"
      else -> "other"
    })
    channel?.send(event)
  }

  override fun onDestroy(activity: AppCompatActivity) { // the activity closed: its page hears nothing more
    callback?.let {
      try {
        activity.applicationContext.getSystemService(ConnectivityManager::class.java)?.unregisterNetworkCallback(it)
      } catch (e: RuntimeException) {
      }
    }
    callback = null
    channel = null
    if (current === this) current = null
    super.onDestroy(activity)
  }

  @Command
  fun batteryStatus(invoke: Invoke) {
    val power = activity.getSystemService(Context.POWER_SERVICE) as PowerManager
    val answer = JSObject()
    answer.put("unrestricted", power.isIgnoringBatteryOptimizations(activity.packageName))
    invoke.resolve(answer)
  }

  /** Android's own question; where a phone doesn't have it, its list of apps. Only when you ask for it in Settings:
   *  the foreground service already keeps the network in Doze (docs/design/android.md, "Staying connected"). */
  @Command
  fun batteryAsk(invoke: Invoke) {
    try {
      activity.startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
        Uri.parse("package:${activity.packageName}")))
    } catch (e: ActivityNotFoundException) {
      activity.startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
    }
    invoke.resolve()
  }

  companion object {
    @Volatile private var current: KeepAlivePlugin? = null

    /** The notification's Disconnect: disconnects every cluster. False: nothing is listening. */
    fun disconnectAll(): Boolean {
      val channel = current?.channel ?: return false
      val event = JSObject()
      event.put("kind", "disconnect")
      channel.send(event)
      return true
    }

    /** Periodic AlarmManager pulse: asks the backend to send one SSH keepalive per live connection. */
    fun heartbeat() {
      val channel = current?.channel ?: return
      val event = JSObject()
      event.put("kind", "heartbeat")
      channel.send(event)
    }
  }
}
