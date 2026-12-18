cd "${${(%):-%x}:A:h:h}" || return 1
source scripts/classroom.zsh "$PWD/inclass_results"
