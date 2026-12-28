// One MaaCore command per process. Only the parent knows the frame and device.
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#include <winsock2.h>
#include <windows.h>
#include <fcntl.h>
#include <io.h>
static VOID CALLBACK expire(PVOID arg, BOOLEAN fired) {
    (void)arg;
    (void)fired;
    ExitProcess(1);
}
#else
#include <arpa/inet.h>
#include <sys/socket.h>
#include <unistd.h>
typedef int SOCKET;
#define INVALID_SOCKET (-1)
#define closesocket close
#endif

static int receive_all(SOCKET sock, char *data, int len) {
    while (len > 0) {
        int n = (int)recv(sock, data, len, 0);
        if (n <= 0) return 0;
        data += n;
        len -= n;
    }
    return 1;
}

static int request(SOCKET sock, int argc, char **argv) {
    const char *endpoint = getenv("MOWER_MAA_BRIDGE");
    if (!endpoint) return 1;
    char *end;
    long port = strtol(endpoint, &end, 10);
    if (port < 1 || port > 65535 || *end != ':' || strlen(end + 1) != 64) return 1;

    char cmd[256];
    memcpy(cmd, end + 1, 64);
    size_t used = 64;
    for (int i = 1; i < argc; ++i) {
        size_t len = strlen(argv[i]);
        if (used + len + 2 > sizeof(cmd) || strpbrk(argv[i], "\r\n")) return 1;
        cmd[used++] = ' ';
        memcpy(cmd + used, argv[i], len);
        used += len;
    }
    cmd[used++] = '\n';

    struct sockaddr_in addr = {0};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    addr.sin_port = htons((uint16_t)port);
    if (connect(sock, (struct sockaddr *)&addr, sizeof(addr))) return 1;
    if (send(sock, cmd, (int)used, 0) != (int)used) return 1;

    uint32_t size;
    if (!receive_all(sock, (char *)&size, sizeof(size))) return 1;
    size = ntohl(size);
    if (!size || size > 8 * 1024 * 1024) return 1;
    // Stream directly into the MaaCore pipe without a full-frame allocation.
    char buffer[65536];
    while (size) {
        size_t chunk = size < sizeof(buffer) ? size : sizeof(buffer);
        if (!receive_all(sock, buffer, (int)chunk)) return 1;
        if (fwrite(buffer, 1, chunk, stdout) != chunk) return 1;
        size -= (uint32_t)chunk;
    }
    return fflush(stdout) != 0;
}

int main(int argc, char **argv) {
    if (argc < 2 || !strcmp(argv[1], "disabled")) return 1;
#ifdef _WIN32
    WSADATA data;
    HANDLE timer;
    if (!CreateTimerQueueTimer(&timer, NULL, expire, NULL, 15000, 0, WT_EXECUTEONLYONCE)) return 1;
    if (WSAStartup(MAKEWORD(2, 2), &data)) return 1;
    if (_fileno(stdout) < 0 || _setmode(_fileno(stdout), _O_BINARY) < 0) return 1;
#else
    alarm(15);
#endif
    SOCKET sock = socket(AF_INET, SOCK_STREAM, 0);
    if (sock == INVALID_SOCKET) return 1;
    int status = request(sock, argc, argv);
    closesocket(sock);
#ifdef _WIN32
    WSACleanup();
#endif
    return status;
}
