plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.plugin.compose")
}

// ABIs to build: arm64-v8a for phones (and the arm64 emulator); add x86_64 with -PnativeAbis=arm64-v8a,x86_64.
val nativeAbis: List<String> =
    (project.findProperty("nativeAbis") as String? ?: "arm64-v8a").split(",").map { it.trim() }.filter { it.isNotEmpty() }

android {
    namespace = "app.livetrans"
    compileSdk {
        version = release(36) { minorApiLevel = 1 }
    }
    ndkVersion = "30.0.16248370"

    defaultConfig {
        applicationId = "app.livetrans"
        minSdk = 29 // AudioPlaybackCaptureConfiguration
        targetSdk = 36
        versionCode = 1
        versionName = "0.1.0"
        ndk { abiFilters += nativeAbis }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            // Signed with the debug key so it installs for testing; a real release needs its own key.
            signingConfig = signingConfigs.getByName("debug")
        }
    }
    buildFeatures {
        compose = true
        buildConfig = true
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    sourceSets {
        getByName("main").jniLibs.directories.add("build/native/jniLibs")
    }
    packaging {
        // Compressed in the APK (the Rust library shrinks to about a third), unpacked on install.
        jniLibs.useLegacyPackaging = true
    }
}

kotlin {
    jvmToolchain(21)
}

// With -Psnapdragon, llama.cpp for arm64-v8a is built in Qualcomm's toolchain image (Docker) with
// the Hexagon NPU and OpenCL (Adreno) backends as well as Vulkan; see README.md.
val snapdragon: Boolean = (project.findProperty("snapdragon") as String?)?.let { it != "false" } ?: false

// llama.cpp, the C++ glue and the Rust engine, built by build-native.sh (see README.md).
val buildNative = tasks.register<Exec>("buildNative") {
    workingDir = rootDir
    commandLine(listOf("sh", "build-native.sh") + (if (snapdragon) listOf("--snapdragon") else emptyList()) + nativeAbis)
    inputs.property("snapdragon", snapdragon)
    inputs.property("backends", System.getenv("LIVETRANS_BACKENDS") ?: "vulkan")
    inputs.dir("${rootDir}/native").withPropertyName("native")
    inputs.dir("${rootDir}/rust/src").withPropertyName("rust")
    inputs.file("${rootDir}/rust/Cargo.toml")
    inputs.file("${rootDir}/build-native.sh")
    inputs.dir("${rootDir}/../desktop/core/src").withPropertyName("core")
    inputs.dir("${rootDir}/../desktop/vad/src").withPropertyName("vad")
    outputs.dir("build/native/jniLibs")
}
tasks.named("preBuild") { dependsOn(buildNative) }

// Versions that build against the android-36.1 platform (newer ones need compileSdk 37).
dependencies {
    val composeBom = platform("androidx.compose:compose-bom:2026.06.01")
    implementation(composeBom)
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-extended:1.7.8")
    implementation("androidx.activity:activity-compose:1.12.4")
    implementation("androidx.core:core-ktx:1.18.0")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.10.0")
    implementation("com.google.mlkit:translate:17.0.3")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-play-services:1.11.0")
}
