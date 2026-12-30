package com.operation.employee.data

import androidx.room.Dao
import androidx.room.Insert
import androidx.room.Query

@Dao
interface PendingLocationDao {
    @Insert
    suspend fun insert(location: PendingLocation): Long

    @Query("SELECT * FROM pending_locations ORDER BY id ASC LIMIT :limit")
    suspend fun oldest(limit: Int): List<PendingLocation>

    @Query("DELETE FROM pending_locations WHERE id IN (:ids)")
    suspend fun delete(ids: List<Long>)
}
