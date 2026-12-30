package com.operation.employee.data

import androidx.room.Entity
import androidx.room.PrimaryKey
import com.google.gson.annotations.SerializedName

@Entity(tableName = "pending_locations")
data class PendingLocation(
    @PrimaryKey(autoGenerate = true)
    val id: Long = 0,
    @SerializedName("employee_id")
    val employeeId: String,
    val latitude: Double,
    val longitude: Double,
    val speed: Float,
    @SerializedName("battery_percent")
    val batteryPercent: Int,
    @SerializedName("is_charging")
    val isCharging: Boolean,
    @SerializedName("network_type")
    val networkType: String,
    @SerializedName("data_on")
    val dataOn: Boolean,
    @SerializedName("wifi_on")
    val wifiOn: Boolean,
    @SerializedName("gps_on")
    val gpsOn: Boolean,
    @SerializedName("is_mock")
    val isMock: Boolean,
    @SerializedName("timestamp")
    val timestamp: String,
)

data class LocationPayload(
    @SerializedName("employee_id")
    val employeeId: String,
    @SerializedName("lat")
    val latitude: Double,
    @SerializedName("lon")
    val longitude: Double,
    val speed: Float,
    @SerializedName("battery_percent")
    val batteryPercent: Int,
    @SerializedName("is_charging")
    val isCharging: Boolean,
    @SerializedName("network_type")
    val networkType: String,
    @SerializedName("data_on")
    val dataOn: Boolean,
    @SerializedName("wifi_on")
    val wifiOn: Boolean,
    @SerializedName("gps_on")
    val gpsOn: Boolean,
    @SerializedName("is_mock")
    val isMock: Boolean,
    @SerializedName("timestamp")
    val timestamp: String,
) {
    companion object {
        fun from(pending: PendingLocation) = LocationPayload(
            employeeId = pending.employeeId,
            latitude = pending.latitude,
            longitude = pending.longitude,
            speed = pending.speed,
            batteryPercent = pending.batteryPercent,
            isCharging = pending.isCharging,
            networkType = pending.networkType,
            dataOn = pending.dataOn,
            wifiOn = pending.wifiOn,
            gpsOn = pending.gpsOn,
            isMock = pending.isMock,
            timestamp = pending.timestamp,
        )
    }
}
