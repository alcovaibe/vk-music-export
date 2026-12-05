package app.alcovaibe.vkmusicexport.music

/** Fixed categories only; exception messages, paths, database payloads and IDs are never logged. */
internal fun catalogStorageFailureKind(error: Exception): String = when(error) {
    is android.database.sqlite.SQLiteDatabaseCorruptException -> "SQLITE_CORRUPT"
    is android.database.sqlite.SQLiteFullException -> "SQLITE_FULL"
    is android.database.sqlite.SQLiteConstraintException -> "SQLITE_CONSTRAINT"
    is android.database.sqlite.SQLiteException -> "SQLITE_OTHER"
    is SecurityException -> "PERMISSION"
    is IllegalArgumentException -> "INVALID_ARGUMENT"
    is java.io.IOException -> "IO"
    is MusicFailure -> error.code.name
    else -> "OTHER"
}
