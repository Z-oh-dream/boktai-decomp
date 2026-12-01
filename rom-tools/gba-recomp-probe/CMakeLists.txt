# SPDX-License-Identifier: MPL-2.0

cmake_minimum_required(VERSION 3.24)
project(boksol_gba_probe LANGUAGES C CXX)

set(BOKSOL_GBARECOMP_SOURCE "" CACHE PATH "Local GBARecomp source directory")
set(BOKSOL_GBA_ROM "" CACHE FILEPATH "Local Boktai GBA ROM")
if(NOT EXISTS "${BOKSOL_GBARECOMP_SOURCE}/CMakeLists.txt" OR
   NOT EXISTS "${BOKSOL_GBA_ROM}")
    message(FATAL_ERROR "Set BOKSOL_GBARECOMP_SOURCE and BOKSOL_GBA_ROM")
endif()
file(READ "${BOKSOL_GBA_ROM}" game_code OFFSET 172 LIMIT 4 HEX)
if(NOT game_code STREQUAL "5533324a" AND NOT game_code STREQUAL "5533334a")
    message(FATAL_ERROR "Expected a U32J or U33J cartridge")
endif()
file(SHA1 "${BOKSOL_GBA_ROM}" rom_sha1)
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${BOKSOL_GBA_ROM}")

set(BOKSOL_GBA_BIOS "" CACHE FILEPATH "Matching local BIOS image for the optional session library")
if(BOKSOL_GBA_BIOS)
    file(SIZE "${BOKSOL_GBA_BIOS}" bios_size)
    if(NOT bios_size EQUAL 16384 OR
       NOT EXISTS "${GBARECOMP_GENERATED_BIOS_DIR}/bios_recompiled.cpp" OR
       NOT EXISTS "${GBARECOMP_GENERATED_BIOS_DIR}/bios_dispatch_table.cpp")
        message(FATAL_ERROR "The session library needs a 16 KiB BIOS and its generated BIOS sources")
    endif()
    file(SHA1 "${BOKSOL_GBA_BIOS}" bios_sha1)
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${BOKSOL_GBA_BIOS}")
    set(CMAKE_POSITION_INDEPENDENT_CODE ON)
endif()
add_subdirectory("${BOKSOL_GBARECOMP_SOURCE}" gbarecomp EXCLUDE_FROM_ALL)

set(cart_name "cart-${rom_sha1}")
set(cart_dir "${CMAKE_CURRENT_BINARY_DIR}/${cart_name}")
set(cart_sources "${cart_dir}/dispatch_table.cpp" "${cart_dir}/symbol_map.cpp")
foreach(shard IN ITEMS 000 001 002 003 004 005 006 007 008 009 010 011)
    list(APPEND cart_sources "${cart_dir}/recompiled_${shard}.cpp")
endforeach()
add_custom_command(
    OUTPUT ${cart_sources} "${cart_dir}/recompiled.h"
    COMMAND "${CMAKE_COMMAND}" -E copy_if_different "${BOKSOL_GBA_ROM}" input.gba
    COMMAND "$<TARGET_FILE:gba_recompile>" --rom input.gba --out "${cart_name}" --codegen-shards 12
    DEPENDS gba_recompile "${BOKSOL_GBA_ROM}"
    WORKING_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}"
    VERBATIM)

add_library(boksol_gba_cart OBJECT ${cart_sources})
target_compile_features(boksol_gba_cart PRIVATE cxx_std_20)
target_link_gbarecomp_runtime_stack(boksol_gba_cart)

add_executable(boksol_gba_probe main.cpp $<TARGET_OBJECTS:boksol_gba_cart>)
target_compile_features(boksol_gba_probe PRIVATE cxx_std_20)
target_compile_definitions(boksol_gba_probe PRIVATE BOKSOL_GBA_ROM_SHA1="${rom_sha1}")
target_include_directories(boksol_gba_probe PRIVATE "${cart_dir}")
target_link_gbarecomp_runtime_stack(boksol_gba_probe)
if(WIN32)
    target_link_libraries(boksol_gba_probe PRIVATE ws2_32)
endif()

if(BOKSOL_GBA_BIOS)
    add_library(boksol_gba_session SHARED session.cpp $<TARGET_OBJECTS:boksol_gba_cart>)
    target_include_directories(boksol_gba_session PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/../../native/include")
    target_compile_features(boksol_gba_session PRIVATE cxx_std_20)
    target_compile_definitions(boksol_gba_session PRIVATE BOKSOL_GBA_SESSION_EXPORTS
        BOKSOL_GBA_ROM_SHA1="${rom_sha1}" BOKSOL_GBA_BIOS_SHA1="${bios_sha1}")
    target_link_gbarecomp_runtime_stack(boksol_gba_session)
    if(WIN32)
        target_link_libraries(boksol_gba_session PRIVATE ws2_32)
    endif()
endif()
