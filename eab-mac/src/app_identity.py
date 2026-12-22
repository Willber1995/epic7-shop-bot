"""Display branding and stable identifiers for existing update clients."""
from pathlib import Path

APP_DISPLAY_NAME = "第七史诗助手"
APP_SHORT_NAME = "EAB"
APP_WINDOW_TITLE = f"{APP_DISPLAY_NAME} ({APP_SHORT_NAME})"

# Public names; legacy aliases remain supported during the transition.
LEGACY_PACKAGE_NAME = "SecretShopBot-E7"
LEGACY_APP_EXECUTABLE = "SecretShopBot-E7.exe"
LEGACY_UPDATER_EXECUTABLE = "SecretShopBot-Updater.exe"
UPDATE_PACKAGE_NAME = "EAB"
APP_EXECUTABLE = UPDATE_PACKAGE_NAME + ".exe"
UPDATER_EXECUTABLE = "EAB-Updater.exe"
RELEASE_REPOSITORY = "pelierze/EAB"
# 离线分发包：禁止检查 GitHub 更新、下载更新包和远程配置同步，仅使用包内配置。
UPDATES_ENABLED = False
SUPPORTED_RELEASE_REPOSITORIES = (RELEASE_REPOSITORY,)

SUPPORTED_PACKAGE_NAMES = (UPDATE_PACKAGE_NAME, LEGACY_PACKAGE_NAME)
SUPPORTED_APP_EXECUTABLES = (APP_EXECUTABLE, LEGACY_APP_EXECUTABLE)
SUPPORTED_UPDATER_EXECUTABLES = (UPDATER_EXECUTABLE, LEGACY_UPDATER_EXECUTABLE)
UPDATE_MANAGED_FILES = (*SUPPORTED_APP_EXECUTABLES, *SUPPORTED_UPDATER_EXECUTABLES,
                        "_internal", "README.md", "DEPLOY.md", "SECURITY.md",
                        "RELEASE_NOTES.md")


def resolve_executable(directory, names):
    for name in names:
        candidate = Path(directory) / name
        if candidate.is_file():
            return candidate
    raise ValueError("필수 실행 파일 또는 업데이트 프로그램이 없습니다.")


def resolve_app_executable(directory):
    return resolve_executable(directory, SUPPORTED_APP_EXECUTABLES)


def resolve_updater_executable(directory):
    return resolve_executable(directory, SUPPORTED_UPDATER_EXECUTABLES)


def resolve_window_title(title):
    # 简体中文版固定使用中文标题，避免远端/缓存配置把标题改回旧品牌。
    return APP_WINDOW_TITLE
