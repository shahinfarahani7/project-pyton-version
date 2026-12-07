import java.security.KeyStore
import java.security.MessageDigest
import java.util.Properties

plugins {
    id("com.android.application")
    // The Flutter Gradle Plugin must be applied after the Android and Kotlin Gradle plugins.
    id("dev.flutter.flutter-gradle-plugin")
}

// Every published FibonAi APK must carry this signing certificate. Android
// refuses to update an installed app signed with another certificate
// (INSTALL_FAILED_UPDATE_INCOMPATIBLE), and AGP silently creates a fresh debug
// keystore when none exists, so release builds never fall back to it.
val releaseCertificateSha256 = "83da58af77fd8b08bc59ce6f49f3547c64921ae4aef2e3eedda91718277247c5"

// android/key.properties (git-ignored) or EDGEMINT_SIGNING_* variables.
// Without either, the existing key at ~/.android/debug.keystore is used.
val signingProperties = Properties().apply {
    val file = rootProject.file("key.properties")
    if (file.isFile) file.inputStream().use { load(it) }
}

fun signingValue(property: String, environment: String, fallback: String): String =
    signingProperties.getProperty(property)?.takeIf { it.isNotBlank() }
        ?: System.getenv(environment)?.takeIf { it.isNotBlank() }
        ?: fallback

val releaseStoreFile: File = rootProject.file(
    signingValue(
        "storeFile",
        "EDGEMINT_SIGNING_STORE_FILE",
        "${System.getProperty("user.home")}/.android/debug.keystore",
    ),
)
val releaseStorePassword = signingValue("storePassword", "EDGEMINT_SIGNING_STORE_PASSWORD", "android")
val releaseKeyAlias = signingValue("keyAlias", "EDGEMINT_SIGNING_KEY_ALIAS", "androiddebugkey")
val releaseKeyPassword = signingValue("keyPassword", "EDGEMINT_SIGNING_KEY_PASSWORD", "android")

android {
    namespace = "io.edgemint.edgemint_worker"
    compileSdk = flutter.compileSdkVersion
    ndkVersion = flutter.ndkVersion


    buildFeatures {
        buildConfig = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    defaultConfig {
        applicationId = "io.edgemint.edgemint_worker"
        minSdk = 26
        targetSdk = flutter.targetSdkVersion
        versionCode = flutter.versionCode
        versionName = flutter.versionName

        // Single OTA APK (FibonAi.apk): phones need arm64 only. LiteRT-LM /
        // Gemma 4 already require arm64-v8a. Fat multi-ABI APKs were ~318 MB.
        ndk {
            abiFilters.clear()
            abiFilters.add("arm64-v8a")
        }
    }

    androidResources {
        noCompress += listOf("litertlm", "safetensors", "task", "bin", "tflite")
    }

    // abiFilters does not always strip third-party AAR / Native Assets .so files.
    packaging {
        jniLibs {
            excludes += listOf(
                "lib/x86/**",
                "lib/x86_64/**",
                "lib/armeabi-v7a/**",
                // Production PreferredBackend is CPU-only; drop NPU/GPU companions.
                "**/libQnn*.so",
                "**/libLiteRtDispatch_Qualcomm.so",
                "**/libLiteRtGpu*.so",
                "**/libLiteRtOpenCl*.so",
                "**/libLiteRtWebGpu*.so",
                "**/libLiteRtTopK*.so",
            )
        }
    }

    externalNativeBuild {
        cmake {
            path = file("src/main/cpp/CMakeLists.txt")
            version = "3.22.1"
        }
    }

    signingConfigs {
        create("release") {
            storeFile = releaseStoreFile
            storePassword = releaseStorePassword
            keyAlias = releaseKeyAlias
            keyPassword = releaseKeyPassword
        }
    }

    buildTypes {
        release {
            signingConfig = signingConfigs.getByName("release")

            isMinifyEnabled = true
            isShrinkResources = true

            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
        }
    }
}

kotlin {
    compilerOptions {
        jvmTarget = org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17
    }
}

flutter {
    source = "../.."
}

val verifyReleaseSigningCertificate by tasks.registering {
    description = "Fails the release build unless it is signed with the published FibonAi certificate."
    val storeFile = releaseStoreFile
    val storePassword = releaseStorePassword
    val keyAlias = releaseKeyAlias
    val expected = releaseCertificateSha256
    doLast {
        if (!storeFile.isFile) {
            throw GradleException(
                "Release keystore not found: $storeFile. Restore the FibonAi signing keystore " +
                    "(certificate SHA-256 $expected); a new key cannot update installed apps.",
            )
        }
        val certificate = try {
            KeyStore.getInstance(storeFile, storePassword.toCharArray()).getCertificate(keyAlias)
        } catch (error: Exception) {
            throw GradleException("Cannot read release keystore $storeFile: ${error.message}", error)
        } ?: throw GradleException("Release keystore $storeFile has no key alias '$keyAlias'")
        val actual = MessageDigest.getInstance("SHA-256")
            .digest(certificate.encoded)
            .joinToString("") { "%02x".format(it) }
        if (actual != expected) {
            throw GradleException(
                "Release keystore $storeFile has certificate SHA-256 $actual, expected $expected. " +
                    "An APK signed with it cannot update installed FibonAi apps.",
            )
        }
    }
}

tasks.matching { it.name == "preReleaseBuild" }.configureEach {
    dependsOn(verifyReleaseSigningCertificate)
}

// JVM unit tests load a host build of the same libzstd JNI binding the app
// ships. Without a host CMake and C compiler (or on Windows) the native
// decoder tests are skipped, not passed.
val hostZstdDir = layout.buildDirectory.dir("host-zstd")
val buildHostZstd by tasks.registering(Exec::class) {
    description = "Builds the libzstd JNI binding for host JVM unit tests."
    val out = hostZstdDir.get().asFile
    onlyIf { !System.getProperty("os.name").lowercase().contains("windows") }
    inputs.dir("src/main/cpp")
    outputs.dir(out)
    isIgnoreExitValue = true
    commandLine(
        "sh", "-c",
        "cmake -S src/main/cpp -B '$out' -DCMAKE_BUILD_TYPE=Release > '$out.log' 2>&1 && " +
            "cmake --build '$out' >> '$out.log' 2>&1",
    )
}

tasks.withType<Test>().configureEach {
    dependsOn(buildHostZstd)
    val dir = hostZstdDir.get().asFile
    val name = if (System.getProperty("os.name").lowercase().contains("mac")) "libedgemint_zstd.dylib" else "libedgemint_zstd.so"
    systemProperty("edgemint.zstd.hostLibrary", File(dir, name).absolutePath)
}

dependencies {
    testImplementation("junit:junit:4.12")
    // Test only: compresses the frames the decoder tests feed to our own
    // libzstd binding. Not packaged into the app.
    testImplementation("com.github.luben:zstd-jni:1.6.0-1")
    implementation("com.microsoft.onnxruntime:onnxruntime-android:1.19.2")
    implementation("androidx.exifinterface:exifinterface:1.3.7")
    implementation("com.google.android.play:app-update:2.1.0")
}
