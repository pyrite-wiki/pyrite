- **A relative path in `config.yaml` names the same folder from every directory
  (#2495).** It starts at the directory that holds the file. It used to start at
  the working directory, so a repository's own `.pyrite/config.yaml` lost its
  KBs, or opened another index, one folder down. This covers a KB's `path`,
  `settings.index_path`, a repository's `path` and a subscription's
  `local_path`. If you wrote a relative path by hand, check it with
  `pyrite kb list`: in `.pyrite/config.yaml`, the checkout's `kb/` folder is
  `../kb`, not `./kb`.
