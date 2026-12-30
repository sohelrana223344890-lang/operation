package com.operation.employee.tracking

import android.Manifest
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.util.Log
import androidx.core.content.ContextCompat
import com.operation.employee.data.DutyState
import com.operation.employee.data.TokenStore

class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent?) {
        if (intent?.action != Intent.ACTION_BOOT_COMPLETED) return
        if (!DutyState.isOnDuty(context) || TokenStore.token(context) == null) return
        if (ContextCompat.checkSelfPermission(
                context,
                Manifest.permission.ACCESS_FINE_LOCATION,
            ) != PackageManager.PERMISSION_GRANTED
        ) {
            Log.w(TAG, "Duty tracking needs location permission after restart.")
            return
        }
        if (
            Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q &&
            ContextCompat.checkSelfPermission(
                context,
                Manifest.permission.ACCESS_BACKGROUND_LOCATION,
            ) != PackageManager.PERMISSION_GRANTED
        ) {
            Log.w(TAG, "Background location permission is needed to resume duty tracking.")
            return
        }

        val serviceIntent = Intent(context, DutyTrackingService::class.java)
            .setAction(DutyTrackingService.ACTION_START)
        try {
            ContextCompat.startForegroundService(context, serviceIntent)
        } catch (error: IllegalStateException) { // Android 12+ এর ForegroundServiceStartNotAllowedException এর অন্তর্ভুক্ত
            Log.w(TAG, "Android blocked the automatic location-service restart after boot.", error)
        } catch (error: SecurityException) {
            Log.w(TAG, "Location-service restart was denied after boot.", error)
        }
    }

    companion object {
        private const val TAG = "OperationBoot"
    }
}
