"""Report availability of runtime tools. No writes or mount probes."""
import os
import platform
import shutil
import sys
from pathlib import Path
from . import __version__


def report():
    commands={n:shutil.which(n) for n in ('gcc','e2fsck','mke2fs','debugfs','dmsetup','losetup')}
    linux=platform.system()=='Linux'
    flags={name:hasattr(os,name) for name in ('pread','O_NOFOLLOW','O_NONBLOCK')}
    return dict(version=__version__,platform=platform.system(),machine=platform.machine(),python=platform.python_version(),
                commands=commands,reader_primitives=flags,proc_fd=Path('/proc/self/fd').is_dir(),
                analysis_prerequisites=sys.version_info>=(3,8) and all(flags.values()),
                simulator_prerequisites=linux and bool(commands['gcc'] and commands['e2fsck']) and Path('/proc/self/fd').is_dir(),
                limitations=['Simulator also requires libext2fs development headers and a supported clean image; compiler and fsck are checked again at run time.',
                             'No write support for block devices or mounted filesystems.',
                             'No reflink probe, dm-snapshot creation, mount, disk scan or privileged action performed.'])
