package com.operation.employee.data

import com.google.gson.annotations.SerializedName
import retrofit2.Response
import retrofit2.http.Body
import retrofit2.http.Header
import retrofit2.http.POST

data class LoginRequest(
    @SerializedName("employee_id")
    val employeeId: String,
    val pin: String,
)

data class LoginResponse(
    @SerializedName("access_token")
    val accessToken: String?,
    @SerializedName("employee_id")
    val employeeId: String?,
)

interface OperationApi {
    @POST("api/login")
    suspend fun login(@Body request: LoginRequest): Response<LoginResponse>

    @POST("api/location")
    suspend fun postLocation(
        @Header("Authorization") authorization: String,
        @Body payload: LocationPayload,
    ): Response<Unit>
}
