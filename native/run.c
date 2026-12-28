/* Only the runner needs these host operations. Snapshot recovery remains
 * independent of the workspace machinery and the Slop compiler. */
#include "run.h"
#include <err.h>
#include <errno.h>
#include <fcntl.h>
#include <string.h>

int main(int argc, char **argv)
{
    if (argc == 3 && !strcmp(argv[1], "pin")) {
        yard_check_digest(argv[2]);
    } else if (argc == 3 && !strcmp(argv[1], "input")) {
        yard_input_digest(argv[2]);
    } else if (argc >= 5 && (argc-5)%3 == 0 && !strcmp(argv[1], "check")) {
        /* Keep the lock until this supervisor exits, even if its caller
         * is interrupted. Never give the lock to the executable itself. */
        if (fcntl(ATTEMPT_FD, F_SETFD, FD_CLOEXEC) < 0 && errno != EBADF)
            err(1, "protect attempt descriptor");
        yard_check_run(argv[2], argv[3], argv[4], (argc-5)/3, argv+5);
    } else {
        return yard_session(argc, argv);
    }
    return 0;
}
