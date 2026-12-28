/* A Duo stand-in for the fake cluster's login node: after the password (pam_unix), the menu Duo's PAM module shows,
 * answered by option or passcode. What it does is set by files in /var/lib/fakeduo (the tests write them):
 *   mode         approve (no file), deny, disabled (Duo turned the account off), silent (nobody answers the push)
 *   maintenance  present: every sign-in is refused after the password, as during a maintenance window
 * Each answer is a line in /var/lib/fakeduo/pushes.log: "<unix time> <user> <answer> <result>", so a test can count
 * the pushes a sign-in sent (an automatic reconnect must send none). */

#define PAM_SM_AUTH
#include <security/pam_appl.h>
#include <security/pam_ext.h>
#include <security/pam_modules.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define DIR "/var/lib/fakeduo"
#define DISABLED "Your account is disabled and cannot access this application. Please contact your administrator."
#define PASSCODE "123456"

static void setting(const char *name, char *out, size_t size) {
    char path[256];
    snprintf(path, sizeof path, DIR "/%s", name);
    out[0] = 0;
    FILE *f = fopen(path, "r");
    if (!f)
        return;
    if (fgets(out, (int)size, f))
        out[strcspn(out, "\r\n \t")] = 0;
    fclose(f);
}

static int exists(const char *name) {
    char path[256];
    snprintf(path, sizeof path, DIR "/%s", name);
    return access(path, F_OK) == 0;
}

static void note(const char *user, const char *answer, const char *result) {
    FILE *f = fopen(DIR "/pushes.log", "a");
    if (!f)
        return;
    fprintf(f, "%ld %s %s %s\n", (long)time(NULL), user, answer && *answer ? answer : "-", result);
    fclose(f);
}

PAM_EXTERN int pam_sm_authenticate(pam_handle_t *pamh, int flags, int argc, const char **argv) {
    (void)flags;
    (void)argc;
    (void)argv;
    const char *user = NULL;
    if (pam_get_user(pamh, &user, NULL) != PAM_SUCCESS || !user)
        return PAM_AUTH_ERR;
    if (exists("maintenance")) {
        note(user, "-", "maintenance");
        return PAM_AUTH_ERR;
    }
    char mode[64];
    setting("mode", mode, sizeof mode);
    if (strcmp(mode, "disabled") == 0) {
        pam_info(pamh, "%s", DISABLED);  /* as pam_duo says it: its status callback is pam_info */
        note(user, "-", "disabled");
        return PAM_AUTH_ERR;
    }
    char *answer = NULL;
    int rc = pam_prompt(pamh, PAM_PROMPT_ECHO_ON, &answer,
                        "Duo two-factor login for %s\n\nEnter a passcode or select one of the following options:\n\n"
                        " 1. Duo Push to XXX-XXX-1234\n 2. Phone call to XXX-XXX-1234\n\nPasscode or option (1-2): ",
                        user);
    if (rc != PAM_SUCCESS || !answer) {
        free(answer); /* pam_prompt may have set it before failing; free(NULL) is fine */
        note(user, "-", "no-answer");
        return PAM_AUTH_ERR;
    }
    int push = strcmp(answer, "1") == 0 || strcmp(answer, "2") == 0 || strcmp(answer, "push") == 0 ||
               strcmp(answer, "phone") == 0;
    int ok = push ? 1 : strcmp(answer, PASSCODE) == 0;
    if (push && strcmp(mode, "silent") == 0) {
        sleep(60);
        ok = 0;
    } else if (push && strcmp(mode, "deny") == 0) {
        ok = 0;
    }
    if (!ok && push)
        pam_info(pamh, "%s", "Login request denied.");  /* pam_duo's status line when the push is refused */
    note(user, answer, ok ? "approved" : "denied");
    free(answer);
    return ok ? PAM_SUCCESS : PAM_AUTH_ERR;
}

PAM_EXTERN int pam_sm_setcred(pam_handle_t *pamh, int flags, int argc, const char **argv) {
    (void)pamh;
    (void)flags;
    (void)argc;
    (void)argv;
    return PAM_SUCCESS;
}
