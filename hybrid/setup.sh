#!/usr/bin/env bash
# Fetch PDDLStream at a pinned commit and build its FastDownward.
set -e
cd "$(dirname "$0")"
COMMIT=2c7d6f514b07ed018e18710192aa0f91c2e70ee2
if [ ! -d vendor/pddlstream ]; then
  git clone --recursive https://github.com/caelan/pddlstream.git vendor/pddlstream
fi
cd vendor/pddlstream
git checkout -q "$COMMIT"
git submodule update --init --recursive -q
# macOS reports its compiler as "AppleClang", which this old FastDownward rejects.
sed -i.bak 's/STREQUAL "Clang"/MATCHES "Clang"/' downward/src/cmake_modules/FastDownwardMacros.cmake
# Recent clang rejects emplace() of tl::optional<T&> (it calls a member the
# reference specialisation does not have; fixed upstream in tl::optional).
python3 - <<'PY'
p = "downward/src/search/ext/optional.hh"
s = open(p).read()
bad = "    this->construct(std::forward<Args>(args)...);"
i = s.find(bad, s.find(bad) + 1)          # second occurrence: optional<T&>
if i >= 0:
    s = s[:i] + "    m_value = std::addressof(std::forward<Args>(args)...);" + s[i + len(bad):]
    open(p, "w").write(s)
PY
# The bundled FastDownward predates CMake 4: accept its old minimum version.
CMAKE_POLICY_VERSION_MINIMUM=3.5 pixi run --manifest-path ../../pixi.toml ./downward/build.py release
