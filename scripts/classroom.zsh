# Source from an interactive zsh so class_task remains available after a human wait.
class_task() {
  local number="${1:-1}" task_file
  case "$number" in
    1) task_file="$CLASS_SCENARIO/02_task_1.md" ;;
    2) task_file="$CLASS_SCENARIO/03_task_2.md" ;;
    *) print -u2 "请选择 Task 1 或 2"; return 1 ;;
  esac
  [[ -f "$task_file" ]] || { print -u2 "找不到 $task_file"; return 1; }
  .venv/bin/python -u -m multiagent.team --directory "$CLASS_SESSION/team" task --file "$task_file" --export-result "$CLASS_SESSION/Task-$number"
}

class_start() {
  local output_root="${1:-$PWD/Mid_Test_results/classroom}"
  local -a roles
  roles=(inclass_Test/**/01_role_initialization.md(N))
  if (( ${#roles} != 1 )); then
    print -u2 "在 inclass_Test 找到 ${#roles} 份角色文件，请放入一个已解压的 scenario。"
    return 1
  fi
  CLASS_SCENARIO="${roles[1]:h}"
  [[ -f "$CLASS_SCENARIO/02_task_1.md" ]] || { print -u2 "缺少 02_task_1.md"; return 1; }
  mkdir -p "$output_root" || return 1
  CLASS_SESSION="$(mktemp -d "$output_root/session-XXXXXX")" || return 1
  print "本次演示目录 $CLASS_SESSION"
  if [[ -f "$CLASS_SCENARIO/03_task_2.md" ]]; then
    print "Task 1 完成后，在本终端输入 class_task 2 继续。"
  fi
  .venv/bin/python -u -m multiagent.team --directory "$CLASS_SESSION/team" init --roles "$roles[1]" --max-steps 128 --search bing && class_task 1
}
class_start "$@"
