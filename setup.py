from setuptools import find_packages, setup

# Map the Lua namespace to the canonical source tree in pyproject.toml.
setup(packages=[*find_packages('python', include=['reagentlive', 'reagentlive.*']), 'reagentlive.lua'])
