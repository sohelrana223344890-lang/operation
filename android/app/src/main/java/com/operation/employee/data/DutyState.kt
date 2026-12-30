package com.operation.employee.data

import android.content.Context

object DutyState {
    private const val PREFS = "operation_duty"
    private const val ON_DUTY = "on_duty"
    private const val GPS_ON = "gps_on"
    private const val DATA_ON = "data_on"
    private const val NETWORK_TYPE = "network_type"
    private const val BATTERY_PERCENT = "battery_percent"
    private const val LAST_UPDATE = "last_update"
    private const val OVERLAY_ON = "overlay_on"

    fun isOnDuty(context: Context): Boolean = prefs(context).getBoolean(ON_DUTY, false)

    fun isGpsOn(context: Context): Boolean = prefs(context).getBoolean(GPS_ON, false)

    fun isDataOn(context: Context): Boolean = prefs(context).getBoolean(DATA_ON, false)

    fun networkType(context: Context): String? =
        prefs(context).getString(NETWORK_TYPE, null)

    fun batteryPercent(context: Context): Int =
        prefs(context).getInt(BATTERY_PERCENT, -1)

    fun lastUpdate(context: Context): Long = prefs(context).getLong(LAST_UPDATE, 0)

    fun isOverlayOn(context: Context): Boolean = prefs(context).getBoolean(OVERLAY_ON, false)

    fun setOnDuty(context: Context, value: Boolean) {
        prefs(context).edit().putBoolean(ON_DUTY, value).apply()
    }

    fun setOverlayOn(context: Context, value: Boolean) {
        prefs(context).edit().putBoolean(OVERLAY_ON, value).apply()
    }

    fun updateConnectivity(context: Context, gpsOn: Boolean, dataOn: Boolean) {
        prefs(context).edit()
            .putBoolean(GPS_ON, gpsOn)
            .putBoolean(DATA_ON, dataOn)
            .apply()
    }

    fun updateTelemetry(
        context: Context,
        gpsOn: Boolean,
        dataOn: Boolean,
        networkType: String,
        batteryPercent: Int,
    ) {
        prefs(context).edit()
            .putBoolean(GPS_ON, gpsOn)
            .putBoolean(DATA_ON, dataOn)
            .putString(NETWORK_TYPE, networkType)
            .putInt(BATTERY_PERCENT, batteryPercent)
            .apply()
    }

    fun markLocationUpdate(
        context: Context,
        gpsOn: Boolean,
        dataOn: Boolean,
        networkType: String,
        batteryPercent: Int,
    ) {
        prefs(context).edit()
            .putBoolean(GPS_ON, gpsOn)
            .putBoolean(DATA_ON, dataOn)
            .putString(NETWORK_TYPE, networkType)
            .putInt(BATTERY_PERCENT, batteryPercent)
            .putLong(LAST_UPDATE, System.currentTimeMillis())
            .apply()
    }

    private fun prefs(context: Context) =
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
}
