plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

val copyWebUi = tasks.register<Copy>("copyWebUi") {
    from(rootProject.file("../host/web_ui.html"))
    into(layout.projectDirectory.dir("src/main/assets"))
    doFirst {
        val src = rootProject.file("../host/web_ui.html")
        if (!src.isFile) {
            throw GradleException("Bundled deck not found at ${src.absolutePath}")
        }
    }
}

tasks.named("preBuild").configure { dependsOn(copyWebUi) }
tasks.configureEach {
    if (name.contains("merge", ignoreCase = true) && name.contains("Assets", ignoreCase = true)) {
        dependsOn(copyWebUi)
    }
}

android {
    namespace = "tech.nullai.zothlattice"
    compileSdk = 35
    buildToolsVersion = "35.0.0"

    defaultConfig {
        applicationId = "tech.nullai.zothlattice"
        minSdk = 26
        targetSdk = 35
        versionCode = 1
        versionName = "1.0.0"
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro",
            )
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    buildFeatures {
        viewBinding = true
        buildConfig = true
    }

    packaging {
        resources {
            excludes += setOf("META-INF/DEPENDENCIES", "META-INF/LICENSE", "META-INF/LICENSE.txt", "META-INF/NOTICE", "META-INF/NOTICE.txt")
        }
    }
}

dependencies {
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.activity:activity-ktx:1.9.3")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    testImplementation("junit:junit:4.13.2")
}
