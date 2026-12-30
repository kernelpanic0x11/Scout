"""Use Apple's matching compiler and linker when testing on macOS."""
import platform
import subprocess

Import('env')
if platform.system() == 'Darwin':
    def find(name):
        return subprocess.check_output(['xcrun', '--sdk', 'macosx', '--find', name], text=True).strip()
    env.Replace(CC=find('clang'), CXX=find('clang++'), LINK=find('clang++'))
    env.Append(LINKFLAGS=['-fuse-ld=' + find('ld')])
    sdk = subprocess.check_output(['xcrun', '--sdk', 'macosx', '--show-sdk-path'], text=True).strip()
    env.Append(CCFLAGS=['-isysroot', sdk], LINKFLAGS=['-isysroot', sdk])
