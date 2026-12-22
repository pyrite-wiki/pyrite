/* Spike: make fsync a no-op for test processes, on the real filesystem.
 *   cc -shared -fPIC -o nosync.so spike/nosync.c && LD_PRELOAD=$PWD/nosync.so pytest ...
 * What eatmydata(1) does. Loses nothing a test can see: no test pulls the plug. */
int fsync(int fd) { (void)fd; return 0; }
int fdatasync(int fd) { (void)fd; return 0; }
