package com.operation.employee.tracking

import android.Manifest
import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.drawable.GradientDrawable
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.BatteryManager
import android.os.Build
import android.os.IBinder
import android.os.Looper
import android.provider.Settings
import android.telephony.TelephonyManager
import android.util.Log
import android.view.Gravity
import android.view.WindowManager
import android.widget.TextView
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import com.operation.employee.MainActivity
import com.operation.employee.data.ApiClient
import com.operation.employee.data.AppDatabase
import com.operation.employee.data.DutyState
import com.operation.employee.data.LocationPayload
import com.operation.employee.data.PendingLocation
import com.operation.employee.data.TokenStore
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.io.IOException
import java.time.Instant

class DutyTrackingService : Service(), LocationListener {
    private lateinit var locationManager: LocationManager
    private var serviceScope: CoroutineScope? = null
    private var samplingJob: Job? = null
    @Volatile
    private var latestLocation: Location? = null
    private var overlayView: TextView? = null
    private var windowManager: WindowManager? = null

    override fun onCreate() {
        super.onCreate()
        locationManager = getSystemService(LOCATION_SERVICE) as LocationManager
        createNotificationChannel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> stopTracking()
            ACTION_OVERLAY_ON -> showOverlay()
            ACTION_OVERLAY_OFF -> removeOverlay()
            else -> startTracking()
        }
        return if (intent?.action == ACTION_STOP) START_NOT_STICKY else START_STICKY
    }

    private fun startTracking() {
        if (ContextCompat.checkSelfPermission(
                this,
                Manifest.permission.ACCESS_FINE_LOCATION,
            ) != PackageManager.PERMISSION_GRANTED
        ) {
            stopTracking()
            return
        }
        if (TokenStore.token(this) == null || TokenStore.employeeId(this) == null) {
            stopTracking()
            return
        }

        ServiceCompat.startForeground(
            this,
            NOTIFICATION_ID,
            buildNotification(),
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                android.content.pm.ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION
            } else {
                0
            },
        )
        DutyState.setOnDuty(this, true)
        if (serviceScope == null) {
            serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
            registerLocationUpdates()
            samplingJob = serviceScope?.launch { samplingLoop() }
        }
        if (DutyState.isOverlayOn(this)) {
            showOverlay()
        }
        emitOverlayStatus()
    }

    @SuppressLint("MissingPermission")
    private fun registerLocationUpdates() {
        if (ContextCompat.checkSelfPermission(
                this,
                Manifest.permission.ACCESS_FINE_LOCATION,
            ) != PackageManager.PERMISSION_GRANTED
        ) {
            return
        }
        listOf(LocationManager.GPS_PROVIDER, LocationManager.NETWORK_PROVIDER)
            .filter { provider ->
                try {
                    locationManager.isProviderEnabled(provider)
                } catch (error: IllegalArgumentException) {
                    false
                } catch (error: SecurityException) {
                    false
                }
            }
            .forEach { provider ->
                try {
                    locationManager.requestLocationUpdates(
                        provider,
                        LOCATION_INTERVAL_MS,
                        0f,
                        this,
                        Looper.getMainLooper(),
                    )
                    locationManager.getLastKnownLocation(provider)?.let { lastKnown ->
                        if (
                            latestLocation == null ||
                            lastKnown.time > (latestLocation?.time ?: 0L)
                        ) {
                            latestLocation = lastKnown
                        }
                    }
                } catch (error: SecurityException) {
                    Log.w(TAG, "Location permission was revoked while duty tracking was active.")
                } catch (error: IllegalArgumentException) {
                    Log.w(TAG, "Location provider is unavailable.")
                }
            }
    }

    private suspend fun samplingLoop() {
        while (currentCoroutineContext().isActive) {
            val location = latestLocation
            val network = networkState()
            val gpsOn = gpsEnabled()
            val battery = batteryState()
            DutyState.updateTelemetry(
                this,
                gpsOn,
                network.dataOn,
                network.type,
                battery.percent,
            )
            emitOverlayStatus()

            if (
                location != null &&
                System.currentTimeMillis() - location.time <= MAX_LOCATION_AGE_MS
            ) {
                val sample = PendingLocation(
                    employeeId = TokenStore.employeeId(this) ?: return,
                    latitude = location.latitude,
                    longitude = location.longitude,
                    speed = if (location.hasSpeed()) location.speed else 0f,
                    batteryPercent = battery.percent,
                    isCharging = battery.charging,
                    networkType = network.type,
                    dataOn = network.dataOn,
                    wifiOn = network.wifiOn,
                    gpsOn = gpsOn,
                    isMock = location.isMockLocation(),
                    timestamp = Instant.ofEpochMilli(location.time).toString(),
                )
                transmitOrQueue(sample)
            }
            delay(LOCATION_INTERVAL_MS)
        }
    }

    private suspend fun transmitOrQueue(sample: PendingLocation) {
        val dao = AppDatabase.get(this).pendingLocationDao()
        val token = TokenStore.token(this)
        if (token == null) {
            dao.insert(sample)
            return
        }

        if (!sample.dataOn) {
            dao.insert(sample)
            return
        }

        try {
            val pending = dao.oldest(MAX_BATCH_SIZE)
            for (record in pending) {
                val response = ApiClient.api.postLocation(
                    authorization = "Bearer $token",
                    payload = LocationPayload.from(record),
                )
                if (!response.isSuccessful) {
                    Log.w(TAG, "A queued location upload was rejected: HTTP ${response.code()}.")
                    dao.insert(sample)
                    return
                }
                dao.delete(listOf(record.id))
            }

            if (dao.oldest(1).isNotEmpty()) {
                dao.insert(sample)
                return
            }
            val response = ApiClient.api.postLocation(
                authorization = "Bearer $token",
                payload = LocationPayload.from(sample),
            )
            if (!response.isSuccessful) {
                Log.w(TAG, "A location upload was rejected: HTTP ${response.code()}.")
                dao.insert(sample)
            }
        } catch (error: IOException) {
            Log.w(TAG, "Location upload is unavailable; saving the sample offline.")
            dao.insert(sample)
        } catch (error: CancellationException) {
            throw error
        }
    }

    override fun onLocationChanged(location: Location) {
        latestLocation = location
        val network = networkState()
        DutyState.markLocationUpdate(
            this,
            gpsEnabled(),
            network.dataOn,
            network.type,
            batteryState().percent,
        )
        emitOverlayStatus()
    }

    @Deprecated("Deprecated in Android API")
    override fun onStatusChanged(provider: String?, status: Int, extras: android.os.Bundle?) = Unit

    override fun onProviderEnabled(provider: String) {
        val network = networkState()
        val battery = batteryState()
        DutyState.updateTelemetry(this, gpsEnabled(), network.dataOn, network.type, battery.percent)
        emitOverlayStatus()
    }

    override fun onProviderDisabled(provider: String) {
        val network = networkState()
        val battery = batteryState()
        DutyState.updateTelemetry(this, gpsEnabled(), network.dataOn, network.type, battery.percent)
        emitOverlayStatus()
    }

    private fun networkState(): NetworkState {
        val connectivity =
            getSystemService(CONNECTIVITY_SERVICE) as ConnectivityManager
        val capabilities = connectivity.activeNetwork?.let(connectivity::getNetworkCapabilities)
        val dataOn = capabilities?.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) == true
        val wifiOn = capabilities?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true
        val cellularOn =
            capabilities?.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) == true
        val networkType = when {
            wifiOn -> "Wi-Fi"
            !dataOn -> "Offline"
            cellularOn -> cellularGeneration()
            else -> "Connected"
        }
        return NetworkState(networkType, dataOn, wifiOn)
    }

    private fun cellularGeneration(): String {
        if (ContextCompat.checkSelfPermission(
                this,
                Manifest.permission.READ_PHONE_STATE,
            ) != PackageManager.PERMISSION_GRANTED
        ) {
            return "Cellular"
        }
        return try {
            val telephony = getSystemService(TELEPHONY_SERVICE) as TelephonyManager
            when (telephony.dataNetworkType) {
                TelephonyManager.NETWORK_TYPE_LTE,
                TelephonyManager.NETWORK_TYPE_IWLAN -> "4G"
                TelephonyManager.NETWORK_TYPE_NR -> "5G"
                TelephonyManager.NETWORK_TYPE_UMTS,
                TelephonyManager.NETWORK_TYPE_HSPA,
                TelephonyManager.NETWORK_TYPE_HSDPA,
                TelephonyManager.NETWORK_TYPE_HSUPA -> "3G"
                TelephonyManager.NETWORK_TYPE_GPRS,
                TelephonyManager.NETWORK_TYPE_EDGE -> "2G"
                else -> "Cellular"
            }
        } catch (error: SecurityException) {
            "Cellular"
        }
    }

    private fun gpsEnabled(): Boolean =
        try {
            locationManager.isProviderEnabled(LocationManager.GPS_PROVIDER)
        } catch (error: IllegalArgumentException) {
            false
        } catch (error: SecurityException) {
            false
        }

    private fun batteryState(): BatteryState {
        val battery = registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        val level = battery?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) ?: -1
        val scale = battery?.getIntExtra(BatteryManager.EXTRA_SCALE, -1) ?: -1
        val status = battery?.getIntExtra(BatteryManager.EXTRA_STATUS, -1) ?: -1
        val plugged = battery?.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) ?: 0
        val percent = if (level >= 0 && scale > 0) level * 100 / scale else 0
        val charging = plugged != 0 ||
            status == BatteryManager.BATTERY_STATUS_CHARGING ||
            status == BatteryManager.BATTERY_STATUS_FULL
        return BatteryState(percent, charging)
    }

    @Suppress("DEPRECATION")
    private fun Location.isMockLocation(): Boolean =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) isMock else isFromMockProvider

    private fun stopTracking() {
        samplingJob?.cancel()
        samplingJob = null
        serviceScope?.cancel()
        serviceScope = null
        try {
            locationManager.removeUpdates(this)
        } catch (error: IllegalArgumentException) {
            Log.w(TAG, "Location updates were already removed.")
        } catch (error: SecurityException) {
            Log.w(TAG, "Location permission was revoked before duty tracking stopped.")
        }
        DutyState.setOnDuty(this, false)
        DutyState.setOverlayOn(this, false)
        DutyState.updateConnectivity(this, gpsOn = false, dataOn = false)
        removeOverlay()
        ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    private fun buildNotification(): Notification {
        val openApp = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val stopDuty = PendingIntent.getService(
            this,
            1,
            Intent(this, DutyTrackingService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.ic_menu_mylocation)
            .setContentTitle("OPERATION — ON DUTY")
            .setContentText("সম্মতিতে location tracking চালু আছে")
            .setContentIntent(openApp)
            .setOngoing(true)
            .setCategory(NotificationCompat.CATEGORY_SERVICE)
            .addAction(0, "ডিউটি বন্ধ", stopDuty)
            .build()
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                CHANNEL_ID,
                "OPERATION duty tracking",
                NotificationManager.IMPORTANCE_LOW,
            ).apply {
                description = "ডিউটির সময় চলমান location tracking notification"
                setShowBadge(false)
            }
            (getSystemService(NOTIFICATION_SERVICE) as NotificationManager)
                .createNotificationChannel(channel)
        }
    }

    private fun showOverlay() {
        if (!Settings.canDrawOverlays(this) || overlayView != null) return
        val dot = TextView(this).apply {
            text = " "
            background = dotBackground()
            contentDescription = "OPERATION duty status"
        }
        val layoutParams = WindowManager.LayoutParams(
            dp(36),
            dp(36),
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL or
                WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE,
            PixelFormat.TRANSLUCENT,
        ).apply {
            gravity = Gravity.TOP or Gravity.END
            x = dp(12)
            y = dp(120)
        }
        try {
            windowManager = getSystemService(WINDOW_SERVICE) as WindowManager
            windowManager?.addView(dot, layoutParams)
            overlayView = dot
            emitOverlayStatus()
        } catch (error: SecurityException) {
            Log.w(TAG, "Overlay permission is not available.")
        }
    }

    private fun emitOverlayStatus() {
        val color = when {
            !DutyState.isOnDuty(this) -> Color.GRAY
            !DutyState.isGpsOn(this) ||
                !DutyState.isDataOn(this) ||
                DutyState.lastUpdate(this) == 0L ||
                System.currentTimeMillis() - DutyState.lastUpdate(this) > MAX_LOCATION_AGE_MS ->
                Color.RED
            else -> Color.rgb(21, 101, 192)
        }
        (overlayView?.background as? GradientDrawable)?.setColor(color)
    }

    private fun dotBackground() = GradientDrawable().apply {
        shape = GradientDrawable.OVAL
        setColor(Color.GRAY)
        setStroke(dp(2), Color.WHITE)
    }

    private fun removeOverlay() {
        overlayView?.let { view ->
            try {
                windowManager?.removeView(view)
            } catch (error: IllegalArgumentException) {
                Log.w(TAG, "Floating status dot was already removed.")
            }
        }
        overlayView = null
    }

    private fun dp(value: Int): Int =
        (value * resources.displayMetrics.density).toInt()

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        samplingJob?.cancel()
        serviceScope?.cancel()
        try {
            locationManager.removeUpdates(this)
        } catch (error: IllegalArgumentException) {
            Log.w(TAG, "Location updates were already removed.")
        } catch (error: SecurityException) {
            Log.w(TAG, "Location permission was revoked as service stopped.")
        }
        removeOverlay()
        super.onDestroy()
    }

    private data class NetworkState(
        val type: String,
        val dataOn: Boolean,
        val wifiOn: Boolean,
    )

    private data class BatteryState(val percent: Int, val charging: Boolean)

    companion object {
        private const val TAG = "OperationDuty"
        private const val CHANNEL_ID = "operation_duty_tracking"
        private const val NOTIFICATION_ID = 7001
        private const val LOCATION_INTERVAL_MS = 30_000L
        private const val MAX_LOCATION_AGE_MS = 60_000L
        private const val MAX_BATCH_SIZE = 100

        const val ACTION_START = "com.operation.employee.action.START_DUTY"
        const val ACTION_STOP = "com.operation.employee.action.STOP_DUTY"
        const val ACTION_OVERLAY_ON = "com.operation.employee.action.OVERLAY_ON"
        const val ACTION_OVERLAY_OFF = "com.operation.employee.action.OVERLAY_OFF"
    }
}
