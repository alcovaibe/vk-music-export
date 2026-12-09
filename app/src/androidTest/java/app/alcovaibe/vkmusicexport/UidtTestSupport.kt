package app.alcovaibe.vkmusicexport

import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.ParcelFileDescriptor
import android.util.Log
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.coroutines.*

/** Preserve the original assertion/timeout even when cleanup itself fails. */
internal suspend fun <T> withTestCleanup(cleanup: suspend () -> Unit, block: suspend () -> T): T {
    var primary: Throwable? = null
    try {
        return block()
    } catch (failure: Throwable) {
        primary = failure
        throw failure
    } finally {
        try {
            withContext(NonCancellable) { cleanup() }
        } catch (failure: Throwable) {
            val original = primary
            if (original == null) throw failure
            if (original !== failure) original.addSuppressed(failure)
        }
    }
}

/** Collect real scheduler/network evidence before the test cancels its job. */
internal suspend fun <T> awaitUidt(timeoutMillis: Long, jobId: Int, block: suspend CoroutineScope.() -> T): T {
    try {
        return withTimeout(timeoutMillis, block)
    } catch (failure: TimeoutCancellationException) {
        withContext(NonCancellable + Dispatchers.IO) {
            try {
                val instrumentation = InstrumentationRegistry.getInstrumentation()
                val context = instrumentation.targetContext
                val connectivity = context.getSystemService(ConnectivityManager::class.java)
                val capabilities = connectivity.getNetworkCapabilities(connectivity.activeNetwork)
                val validated = capabilities?.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED) == true
                val internet = capabilities?.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) == true
                val command = "cmd jobscheduler get-job-state ${context.packageName} $jobId"
                val state = ParcelFileDescriptor.AutoCloseInputStream(instrumentation.uiAutomation.executeShellCommand(command))
                    .bufferedReader().use { it.readText().trim().take(1000) }
                Log.e("VKUidtTest", "job=$jobId internet=$internet validated=$validated scheduler=$state")
            } catch (diagnostic: Exception) {
                Log.e("VKUidtTest", "UIDT diagnostic unavailable: ${diagnostic.javaClass.simpleName}")
            }
        }
        throw failure
    }
}
