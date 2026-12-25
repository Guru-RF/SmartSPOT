#include "tls.h"
#include "pki.h"
#include "log.h"

#include <errno.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>

#include <openssl/ssl.h>
#include <openssl/err.h>

struct tls {
    SSL_CTX *ctx;
    SSL     *ssl;
    int      fd;
};

static void set_timeout(int fd, int seconds)
{
    struct timeval tv = { seconds, 0 };
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof tv);
}

tls_t *tls_client_start(int fd, const char *state_dir, const char *callsign)
{
    tls_t *t = calloc(1, sizeof *t);
    if (!t) return NULL;
    t->fd = fd;

    t->ctx = SSL_CTX_new(TLS_client_method());
    if (!t->ctx) { log_error("tls: SSL_CTX_new failed"); goto fail; }

    SSL_CTX_set_min_proto_version(t->ctx, TLS1_2_VERSION);
    SSL_CTX_set_max_proto_version(t->ctx, TLS1_2_VERSION);
    /* Accept the server cert (reflector uses its own CA) — matches SVXConnect. */
    SSL_CTX_set_verify(t->ctx, SSL_VERIFY_NONE, NULL);

    /* Present the client identity if we already have a signed cert. */
    if (pki_have_cert(state_dir, callsign)) {
        char crt[512], key[512];
        pki_cert_path(state_dir, callsign, crt, sizeof crt);
        pki_key_path(state_dir, callsign, key, sizeof key);
        if (SSL_CTX_use_certificate_chain_file(t->ctx, crt) != 1)
            log_warn("tls: could not load client cert chain %s", crt);
        else if (SSL_CTX_use_PrivateKey_file(t->ctx, key, SSL_FILETYPE_PEM) != 1)
            log_warn("tls: could not load client key %s", key);
        else if (SSL_CTX_check_private_key(t->ctx) != 1)
            log_warn("tls: client key/cert mismatch");
        else
            log_info("tls: client certificate loaded");
    } else {
        log_info("tls: no client certificate yet (will enroll via CSR)");
    }

    t->ssl = SSL_new(t->ctx);
    if (!t->ssl) { log_error("tls: SSL_new failed"); goto fail; }
    SSL_set_fd(t->ssl, fd);

    /* Generous handshake timeout; steady-state read timeout set afterwards. */
    set_timeout(fd, 10);

    for (int attempt = 0; attempt < 20; attempt++) {
        int r = SSL_connect(t->ssl);
        if (r == 1) {
            set_timeout(fd, 1);   /* short read timeout so the loop can re-check shouldRun */
            log_info("tls: connected (%s)", SSL_get_version(t->ssl));
            return t;
        }
        int e = SSL_get_error(t->ssl, r);
        if (e == SSL_ERROR_WANT_READ || e == SSL_ERROR_WANT_WRITE)
            continue;            /* timed out waiting; retry */
        log_error("tls: handshake failed (ssl_err=%d)", e);
        goto fail;
    }
    log_error("tls: handshake timed out");

fail:
    tls_free(t);
    return NULL;
}

int tls_write(tls_t *t, const void *buf, int len)
{
    int off = 0;
    const unsigned char *p = buf;
    while (off < len) {
        int n = SSL_write(t->ssl, p + off, len - off);
        if (n > 0) { off += n; continue; }
        int e = SSL_get_error(t->ssl, n);
        if (e == SSL_ERROR_WANT_READ || e == SSL_ERROR_WANT_WRITE)
            continue;
        if (e == SSL_ERROR_SYSCALL && (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK))
            continue;
        log_error("tls: SSL_write error (ssl_err=%d)", e);
        return -1;
    }
    return len;
}

int tls_read(tls_t *t, void *buf, int len)
{
    int n = SSL_read(t->ssl, buf, len);
    if (n > 0) return n;
    int e = SSL_get_error(t->ssl, n);
    if (e == SSL_ERROR_WANT_READ || e == SSL_ERROR_WANT_WRITE)
        return -2;   /* timeout / retry */
    if (e == SSL_ERROR_SYSCALL && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR))
        return -2;
    if (e == SSL_ERROR_ZERO_RETURN)
        return -1;   /* clean TLS close */
    return -1;
}

void tls_free(tls_t *t)
{
    if (!t) return;
    if (t->ssl) {
        /* Don't SSL_shutdown — SVXConnect notes close_notify confuses the
         * server; just drop the SSL object and let the caller close the fd. */
        SSL_free(t->ssl);
    }
    if (t->ctx) SSL_CTX_free(t->ctx);
    free(t);
}
