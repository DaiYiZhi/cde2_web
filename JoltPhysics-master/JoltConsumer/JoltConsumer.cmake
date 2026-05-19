# Root
set(JOLT_CONSUMER_ROOT ${PHYSICS_REPO_ROOT}/JoltConsumer)

# Source files
set(JOLT_CONSUMER_SRC_FILES
	${JOLT_CONSUMER_ROOT}/JoltConsumer.cpp
)

# Group source files
source_group(TREE ${JOLT_CONSUMER_ROOT} FILES ${JOLT_CONSUMER_SRC_FILES})
