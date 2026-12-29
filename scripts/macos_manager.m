#import <Cocoa/Cocoa.h>
#include <unistd.h>

int main(void) {
    @autoreleasepool {
        NSURL *directory = NSBundle.mainBundle.bundleURL.URLByDeletingLastPathComponent;
        NSURL *manager = [directory URLByAppendingPathComponent:@"mower.app/Contents/MacOS/manager"];
        const char *path = manager.fileSystemRepresentation;
        // Keep the manager in the installation registered for updates and restarts.
        execl(path, path, (char *)NULL);

        [NSApplication sharedApplication];
        [NSApp setActivationPolicy:NSApplicationActivationPolicyRegular];
        [NSApp activateIgnoringOtherApps:YES];
        NSAlert *alert = [[NSAlert alloc] init];
        alert.messageText = @"无法启动 Mower 多开管理器";
        alert.informativeText = @"请将 mower.app 和 manager.app 一起复制到“应用程序”或同一文件夹，再打开 manager.app。";
        [alert runModal];
        return 1;
    }
}
