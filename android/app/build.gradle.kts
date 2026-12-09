plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "dev.filamenttracker"
    compileSdk = 35

    defaultConfig {
        applicationId = "dev.filamenttracker"
        minSdk = 24
        targetSdk = 35
        // CI sets these from the run number, so every published APK installs as an update.
        versionCode = (System.getenv("VERSION_CODE") ?: "0").toInt() + 100
        versionName = System.getenv("VERSION_NAME") ?: "1.1"
    }

    // One fixed key for every build (created by build-apk.sh), so new APKs install as updates.
    signingConfigs {
        getByName("debug") {
            storeFile = file("../keystore/debug.keystore")
            storePassword = "android"
            keyAlias = "androiddebugkey"
            keyPassword = "android"
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
}

dependencies {
    implementation("androidx.activity:activity-ktx:1.9.3")
}
