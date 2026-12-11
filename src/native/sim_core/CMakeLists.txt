cmake_minimum_required(VERSION 3.20)
project(cde2_sim_core LANGUAGES CXX)

find_package(Threads REQUIRED)
add_library(sim_core_options INTERFACE)
target_compile_features(sim_core_options INTERFACE cxx_std_20)
target_include_directories(sim_core_options INTERFACE "${CMAKE_CURRENT_SOURCE_DIR}/include")
target_link_libraries(sim_core_options INTERFACE Threads::Threads)

set(CDE2_SIM_SANITIZER "" CACHE STRING "Instrumentation: empty, address-undefined, or thread")
set_property(CACHE CDE2_SIM_SANITIZER PROPERTY STRINGS "" address-undefined thread)
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    target_compile_options(sim_core_options INTERFACE -Wall -Wextra -Werror -fno-fast-math -ffp-contract=off)
    target_compile_options(sim_core_options INTERFACE $<$<CONFIG:Distribution>:-O3>)
    target_compile_definitions(sim_core_options INTERFACE $<$<CONFIG:Distribution>:NDEBUG>)
endif()
if(CDE2_SIM_SANITIZER)
    if(CDE2_SIM_SANITIZER STREQUAL "address-undefined")
        set(sanitize -fsanitize=address,undefined)
    elseif(CDE2_SIM_SANITIZER STREQUAL "thread")
        set(sanitize -fsanitize=thread)
    else()
        message(FATAL_ERROR "Unknown CDE2_SIM_SANITIZER: ${CDE2_SIM_SANITIZER}")
    endif()
    target_compile_options(sim_core_options INTERFACE ${sanitize} -g -O1 -fno-omit-frame-pointer -fno-sanitize-recover=all)
    target_link_options(sim_core_options INTERFACE ${sanitize})
endif()

# The shared library exports only the C ABI. Native tests link the same compiled objects.
add_library(sim_core_objects OBJECT
    src/thread_pool.cpp
    src/entity_table.cpp
    src/gravity_field.cpp
    src/controller.cpp
    src/integrator.cpp
    src/orbit_plan.cpp
    src/orbit_step.cpp
    src/adaptive_trail.cpp
    src/spatial_tree.cpp
    src/spatial_query.cpp
    src/world.cpp
    src/abi.cpp
)
target_link_libraries(sim_core_objects PRIVATE sim_core_options)
set_target_properties(sim_core_objects PROPERTIES POSITION_INDEPENDENT_CODE ON
    CXX_VISIBILITY_PRESET hidden VISIBILITY_INLINES_HIDDEN YES)
add_library(cde2_sim_core SHARED $<TARGET_OBJECTS:sim_core_objects>)
target_link_libraries(cde2_sim_core PRIVATE sim_core_options)
target_include_directories(cde2_sim_core PUBLIC "${CMAKE_CURRENT_SOURCE_DIR}/include")
target_compile_features(cde2_sim_core PUBLIC cxx_std_20)

option(CDE2_SIM_BUILD_TESTS "Build standalone tests and the 10,000-entity benchmark" ON)
if(CDE2_SIM_BUILD_TESTS)
    enable_testing()
    add_executable(cde2_sim_core_bench tests/sim_core_bench.cpp)
    add_executable(test_sim_core tests/test_sim_core.cpp)
    add_executable(test_orbit tests/test_orbit.cpp)
    add_executable(test_adaptive_predict tests/test_adaptive_predict.cpp)
    add_executable(test_collision tests/test_collision.cpp)
    foreach(target IN ITEMS cde2_sim_core_bench test_sim_core test_orbit test_collision test_adaptive_predict)
        target_link_libraries(${target} PRIVATE sim_core_objects sim_core_options)
    endforeach()
    if(CDE2_SIM_SANITIZER STREQUAL "thread" AND CMAKE_CXX_COMPILER_ID STREQUAL "GNU" AND
       CMAKE_HOST_SYSTEM_VERSION MATCHES "[Mm]icrosoft")
        # WSL's randomized executable and DSO addresses can collide with GCC TSan's fixed shadow.
        # Scope the address layout to the instrumented test process.
        find_program(SETARCH_EXECUTABLE setarch REQUIRED)
        set(test_launcher "${SETARCH_EXECUTABLE}" "${CMAKE_HOST_SYSTEM_PROCESSOR}" -R)
    endif()
    foreach(suite IN ITEMS rail massive_window controllers entity_ids determinism abi)
        add_test(NAME sim_core.${suite} COMMAND ${test_launcher} $<TARGET_FILE:test_sim_core> ${suite})
    endforeach()
    foreach(suite IN ITEMS dop853 maneuver guidance)
        add_test(NAME sim_core.${suite} COMMAND ${test_launcher} $<TARGET_FILE:test_orbit> ${suite})
    endforeach()
    add_test(NAME sim_core.adaptive_predict COMMAND ${test_launcher} $<TARGET_FILE:test_adaptive_predict>)
    foreach(suite IN ITEMS intervals planet randomized streams volumes)
        add_test(NAME sim_core.collision.${suite} COMMAND ${test_launcher} $<TARGET_FILE:test_collision> ${suite})
    endforeach()
endif()
