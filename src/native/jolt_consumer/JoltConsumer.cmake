# First-party consumer root. Resolve from this file so the consumer remains
# independent from the layout of the vendored Jolt source tree.
set(JOLT_CONSUMER_ROOT "${CMAKE_CURRENT_LIST_DIR}")

# Source files
set(JOLT_CONSUMER_SRC_FILES
	"${JOLT_CONSUMER_ROOT}/JoltConsumer.cpp"
)

# Group source files
source_group(TREE "${JOLT_CONSUMER_ROOT}" FILES ${JOLT_CONSUMER_SRC_FILES})

# Validation must retain NaN/Inf checks. Shared Rail math controls contraction
# locally, preserving the existing Jolt/legacy-linear contraction policy.
if(NOT MSVC)
    set_source_files_properties("${JOLT_CONSUMER_ROOT}/JoltConsumer.cpp"
        PROPERTIES COMPILE_OPTIONS "-fno-fast-math")
endif()
