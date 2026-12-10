pluginManagement {
    resolutionStrategy {
        eachPlugin {
            // Resolve the implementation at exactly the version requested by
            // the shared Kotlin catalog. Strict dependency verification still
            // checks its artifacts; never substitute a different compiler.
            if (requested.id.id == "org.jetbrains.kotlin.plugin.compose" && requested.version != null) {
                useModule("org.jetbrains.kotlin:compose-compiler-gradle-plugin:${requested.version}")
            }
        }
    }
    repositories {
        google {
            content {
                includeGroupByRegex("com\\.android.*")
                includeGroupByRegex("com\\.google.*")
                includeGroupByRegex("androidx.*")
            }
        }
        mavenCentral {
            content {
                // Resolve this marker at the Gradle Plugin Portal, not through a
                // Maven Central probe that can fail with 429 before fallback.
                excludeModule(
                    "org.gradle.toolchains.foojay-resolver-convention",
                    "org.gradle.toolchains.foojay-resolver-convention.gradle.plugin",
                )
            }
        }
        gradlePluginPortal {
            content {
                // The verified Compose marker POM is the Maven Central publication.
                excludeModule("org.jetbrains.kotlin.plugin.compose", "org.jetbrains.kotlin.plugin.compose.gradle.plugin")
            }
        }
    }
}
plugins {
    id("org.gradle.toolchains.foojay-resolver-convention") version "1.0.0"
}
dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        mavenCentral()
    }
}

rootProject.name = "VKMusicExport"
include(":app")

// Capture the resolved settings-plugin graph while the Settings ScriptHandler owns it.
gradle.extra["settingsPluginCoordinates"] = buildscript.configurations.getByName("classpath")
    .incoming.resolutionResult.allComponents.mapNotNull {
        (it.id as? org.gradle.api.artifacts.component.ModuleComponentIdentifier)?.let { id ->
            "${id.group}:${id.module}:${id.version}"
        }
    }.toSortedSet().toList()
