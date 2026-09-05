from enum import StrEnum


class Capability(StrEnum):
    READ_FILES = "read_files"
    WRITE_FILES = "write_files"
    EXECUTE_COMMANDS = "execute_commands"
    USE_GIT = "use_git"
    ACCESS_NETWORK = "access_network"
    QUERY_MODELS = "query_models"
