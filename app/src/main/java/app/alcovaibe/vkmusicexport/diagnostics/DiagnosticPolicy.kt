package app.alcovaibe.vkmusicexport.diagnostics

import kotlinx.serialization.json.*

/** Apply at capture AND export, including journals created by older releases. */
internal object DiagnosticPolicy {
    private val excluded=Regex("auth|oauth|login|credential|token|captcha|validation|identity|access_renewal|configure|forget_access|music_access_management",RegexOption.IGNORE_CASE)
    fun allowed(type: String, fields: Map<String,Any?>): Boolean =
        !excluded.containsMatchIn(type)&&fields.none{(key,value)->
            excluded.containsMatchIn(key)||key in setOf("password","cookie","secret","otp")||
            key in setOf("stage","action","method","screen","detector")&&excluded.containsMatchIn(value?.toString().orEmpty())
        }&&type !in setOf("browser_provider","browser_dispatched","browser_returned")
    fun allowed(record: JsonObject): Boolean {
        val type=(record["type"] as? JsonPrimitive)?.content?:return true
        val fields=(record["data"] as? JsonObject).orEmpty().mapValues{(_,v)->(v as? JsonPrimitive)?.content}
        return allowed(type,fields)
    }
}
