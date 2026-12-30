package com.operation.employee.data

import com.operation.employee.BuildConfig
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

object ApiClient {
    val api: OperationApi by lazy {
        require(BuildConfig.API_BASE_URL.startsWith("https://")) {
            "OPERATION_API_BASE_URL must use HTTPS."
        }
        require(BuildConfig.API_BASE_URL.endsWith("/")) {
            "OPERATION_API_BASE_URL must end with '/'."
        }
        Retrofit.Builder()
            .baseUrl(BuildConfig.API_BASE_URL)
            .addConverterFactory(GsonConverterFactory.create())
            .build()
            .create(OperationApi::class.java)
    }
}
