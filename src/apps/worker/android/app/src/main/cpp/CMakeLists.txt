# libzstd 1.6.0 decompressor (official release zstd-1.6.0.tar.gz,
# SHA-256 2ba599ae2a257976278e7e71e998433a387bfd18aa7b78678229fd5d84f5e9b8;
# only lib/common, lib/decompress and the public headers are vendored) plus a
# JNI binding. Built for Android by the app, and for the host by the JVM tests.
cmake_minimum_required(VERSION 3.22.1)
project(edgemint_zstd C)

set(ZSTD_LIB ${CMAKE_CURRENT_SOURCE_DIR}/zstd/lib)
file(GLOB ZSTD_SOURCES ${ZSTD_LIB}/common/*.c ${ZSTD_LIB}/decompress/*.c)

add_library(edgemint_zstd SHARED edgemint_zstd_jni.c ${ZSTD_SOURCES})
target_include_directories(edgemint_zstd PRIVATE ${ZSTD_LIB} ${ZSTD_LIB}/common)
target_compile_definitions(edgemint_zstd PRIVATE
    ZSTD_DISABLE_ASM=1
    ZSTD_LEGACY_SUPPORT=0
    XXH_NAMESPACE=ZSTD_
    # Export only the JNI entry points, not libzstd's API.
    ZSTDLIB_VISIBLE=
    ZSTDERRORLIB_VISIBLE=)
target_compile_options(edgemint_zstd PRIVATE -O2 -fvisibility=hidden -fstack-protector-strong)

if(ANDROID)
    # 16 KB page alignment for Android 15+ devices.
    target_link_options(edgemint_zstd PRIVATE -Wl,-z,max-page-size=16384 -Wl,--gc-sections)
else()
    find_package(JNI REQUIRED)
    target_include_directories(edgemint_zstd PRIVATE ${JNI_INCLUDE_DIRS})
endif()
