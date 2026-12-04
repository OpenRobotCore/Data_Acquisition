cmake_minimum_required(VERSION 3.20)
project(rgbd_foundationpose_ros)

find_package(ament_cmake REQUIRED)
find_package(ament_cmake_python REQUIRED)
find_package(rosidl_default_generators REQUIRED)

rosidl_generate_interfaces(${PROJECT_NAME}
  "msg/RecorderStatus.msg"
  "srv/SaveFrame.srv"
  "srv/SetRecording.srv"
  "srv/EpisodeControl.srv"
)
ament_export_dependencies(rosidl_default_runtime)

# ROSIDL installs the Python package containing msg/ and srv/. Install the
# recorder modules beside those generated files without replacing __init__.py.
ament_get_python_install_dir(python_install_dir)
set(module_destination "${python_install_dir}/${PROJECT_NAME}")
install(FILES
  "${PROJECT_NAME}/rgbd_recorder_backend_node.py"
  "${PROJECT_NAME}/rgbd_sync_debug_node.py"
  "${PROJECT_NAME}/rqt_rgbd_recorder_plugin.py"
  "${PROJECT_NAME}/py.typed"
  DESTINATION "${module_destination}")
install(DIRECTORY "${PROJECT_NAME}/utils"
  DESTINATION "${module_destination}"
  FILES_MATCHING PATTERN "*.py" PATTERN "__pycache__" EXCLUDE)

# Create executable copies even when the archive extractor discards Unix mode bits.
foreach(script IN ITEMS
  rgbd_recorder_backend_node rgbd_sync_debug_node)
  set(executable "${CMAKE_CURRENT_BINARY_DIR}/recorder_scripts/${script}")
  configure_file("scripts/${script}" "${executable}" COPYONLY
    FILE_PERMISSIONS OWNER_READ OWNER_WRITE OWNER_EXECUTE GROUP_READ GROUP_EXECUTE
      WORLD_READ WORLD_EXECUTE)
  install(PROGRAMS "${executable}" DESTINATION "lib/${PROJECT_NAME}")
endforeach()
install(DIRECTORY config launch
  DESTINATION "share/${PROJECT_NAME}"
  PATTERN "__pycache__" EXCLUDE)
install(FILES plugin.xml DESTINATION "share/${PROJECT_NAME}")

if(BUILD_TESTING)
  find_package(ament_cmake_pytest REQUIRED)
  ament_add_pytest_test(recording_controls test/test_recording_controls_current.py
    ENV "QT_QPA_PLATFORM=offscreen" "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1"
    TIMEOUT 60)
  ament_add_pytest_test(setup_reuse test/test_setup_reuse_current.py
    ENV "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1"
    TIMEOUT 90)
endif()

ament_package()
