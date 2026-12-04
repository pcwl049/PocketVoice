package com.stt.mobile;

import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.util.Arrays;
import java.util.Enumeration;
import java.util.LinkedHashSet;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.locks.ReentrantLock;
import java.util.zip.CRC32;
import java.util.zip.ZipEntry;
import java.util.zip.ZipFile;

final class ModelPackImport {
    private static final String WORK_PREFIX = ".model-import-v2-";
    private static final String DISCARD_PREFIX = ".model-import-discard-";
    private static final ReentrantLock ACCESS = new ReentrantLock();
    private static boolean engineUsesModels;

    private ModelPackImport() {}

    static String install(File modelsRoot, InputStream input) throws IOException {
        ACCESS.lock();
        try {
            return installLocked(modelsRoot, input);
        } finally {
            ACCESS.unlock();
        }
    }

    static boolean beginReading(File modelsRoot) throws IOException {
        if (!ACCESS.tryLock()) return false;
        boolean ready = false;
        try {
            recover(canonicalRoot(modelsRoot));
            ready = true;
            return true;
        } finally {
            if (!ready) ACCESS.unlock();
        }
    }

    static void endReading() {
        ACCESS.unlock();
    }

    // The service owns this flag from native start through the native STOP join.
    static void retainForEngine() {
        if (!ACCESS.isHeldByCurrentThread()) throw new IllegalStateException("Model access lock required");
        engineUsesModels = true;
    }

    static void releaseEngine() {
        ACCESS.lock();
        try {
            engineUsesModels = false;
        } finally {
            ACCESS.unlock();
        }
    }

    private static File canonicalRoot(File root) throws IOException {
        if (!root.isAbsolute()) throw new IOException("模型存储不可用");
        return root.getCanonicalFile();
    }

    private static String installLocked(File modelsRoot, InputStream input) throws IOException {
        File work = null;
        Journal journal = null;
        boolean retireOnExit = true;
        try {
            File root;
            File archive;
            byte[] buffer = new byte[1024 * 1024];
            try (InputStream raw = input) {
                if (engineUsesModels) throw new IOException("请先停止识别，再导入模型");
                root = canonicalRoot(modelsRoot);
                makeDirectory(root);
                recover(root);
                File candidate = new File(root, WORK_PREFIX + UUID.randomUUID());
                if (!candidate.mkdir()) throw new IOException("无法创建模型暂存目录");
                work = candidate;
                archive = new File(work, "pack.zip");
                try (FileOutputStream output = new FileOutputStream(archive)) {
                    int count;
                    while ((count = raw.read(buffer)) != -1) output.write(buffer, 0, count);
                }
            }
            File contents = new File(work, "contents");
            File backups = new File(work, "backups");
            Set<String> folders = extract(archive, contents, buffer);
            if (!archive.delete()) throw new IOException("无法删除暂存压缩包");
            File senseVoice = new File(contents, "sensevoice");
            if (folders.contains("sensevoice")) validateSenseVoice(senseVoice);
            journal = new Journal(root, work);
            retireOnExit = false;
            for (String name : folders) {
                File target = child(root, name);
                File incoming = new File(contents, name);
                if (name.equals("sensevoice") && target.isDirectory()) {
                    for (String artifact : new String[]{"libmodel.so", "model.bin"}) {
                        File old = child(target, artifact);
                        if (!new File(incoming, artifact).exists() && old.exists()) {
                            if (!old.isFile()) throw new IOException("模型路径无效: " + artifact);
                            saveOld(old, new File(new File(backups, name), artifact), journal);
                        }
                    }
                }
                publish(incoming, target, new File(backups, name), journal);
            }
            journal.commit();
            retireOnExit = true;
            return folders.iterator().next();
        } catch (IOException error) {
            if (journal != null) {
                try {
                    journal.rollback();
                    retireOnExit = true;
                } catch (IOException restoreError) {
                    error.addSuppressed(restoreError);
                    throw new IOException("模型恢复未完成，备份保留在 " + work.getName(), error);
                }
            }
            throw error;
        } finally {
            if (work != null && retireOnExit) retire(work);
        }
    }

    private static void recover(File root) throws IOException {
        if (!root.exists()) return;
        File[] pending = root.listFiles((directory, name) ->
                name.startsWith(WORK_PREFIX) || name.startsWith(DISCARD_PREFIX));
        if (pending == null) throw new IOException("无法读取模型目录");
        for (File item : pending) {
            File work = child(root, item.getName());
            if (work.getName().startsWith(DISCARD_PREFIX)) {
                deleteTree(work);
            } else {
                Journal journal = new Journal(root, work);
                if (!journal.committed.exists()) journal.rollback();
                retire(work);
            }
        }
    }

    private static Set<String> extract(File archive, File contents, byte[] buffer) throws IOException {
        Set<String> folders = new LinkedHashSet<>();
        boolean hasFile = false;
        try (ZipFile zip = new ZipFile(archive)) {
            Enumeration<? extends ZipEntry> entries = zip.entries();
            while (entries.hasMoreElements()) {
                ZipEntry entry = entries.nextElement();
                String path = entry.getName().replace('\\', '/');
                boolean directory = path.endsWith("/");
                while (path.startsWith("/") || path.startsWith("./")) {
                    path = path.substring(path.startsWith("/") ? 1 : 2);
                }
                if (directory && path.isEmpty()) continue;
                if (directory && !path.isEmpty()) path = path.substring(0, path.length() - 1);
                String[] parts = path.split("/", -1);
                if (parts.length == 1 && !directory) throw new IOException("模型包必须包含顶层目录");
                File target = contents;
                for (String part : parts) {
                    if (part.isEmpty() || part.equals(".") || part.equals("..")
                            || part.startsWith(".model-import-")) {
                        throw new IOException("非法压缩包路径");
                    }
                    target = new File(target, part);
                }
                folders.add(parts[0]);
                if (directory) {
                    makeDirectory(target);
                    continue;
                }
                makeDirectory(target.getParentFile());
                if (target.exists()) throw new IOException("重复的压缩包路径: " + path);
                CRC32 crc = new CRC32();
                long size = 0;
                try (InputStream input = zip.getInputStream(entry);
                     FileOutputStream output = new FileOutputStream(target)) {
                    int count;
                    while ((count = input.read(buffer)) != -1) {
                        output.write(buffer, 0, count);
                        crc.update(buffer, 0, count);
                        size += count;
                    }
                }
                if (crc.getValue() != entry.getCrc() || size != entry.getSize()) {
                    throw new IOException("模型文件校验失败: " + path);
                }
                hasFile = true;
            }
        }
        if (!hasFile) throw new IOException("压缩包为空");
        return folders;
    }

    private static void validateSenseVoice(File folder) throws IOException {
        File tokens = new File(folder, "tokens.txt");
        File lib = new File(folder, "libmodel.so");
        File context = new File(folder, "model.bin");
        if (!nonemptyFile(tokens) || (!lib.exists() && !context.exists())
                || (lib.exists() && !nonemptyFile(lib))
                || (context.exists() && !nonemptyFile(context))) {
            throw new IOException("SenseVoice 模型包不完整");
        }
    }

    private static boolean nonemptyFile(File file) {
        return file.isFile() && file.length() > 0;
    }

    private static void publish(File source, File target, File backup, Journal journal)
            throws IOException {
        if (target.isDirectory() && source.isDirectory()) {
            File[] children = source.listFiles();
            if (children == null) throw new IOException("无法读取模型目录: " + source.getName());
            for (File item : children) {
                publish(item, child(target, item.getName()), new File(backup, item.getName()), journal);
            }
            return;
        }
        if (target.exists()) {
            if (!target.isFile() || !source.isFile()) {
                throw new IOException("模型路径类型冲突: " + target.getName());
            }
            saveOld(target, backup, journal);
        }
        journal.move(source, target);
    }

    private static File child(File parent, String name) throws IOException {
        File target = new File(parent, name);
        if (!target.getCanonicalFile().equals(target)) throw new IOException("非法模型路径: " + name);
        return target;
    }

    private static void makeDirectory(File dir) throws IOException {
        if (!dir.isDirectory() && !dir.mkdirs()) throw new IOException("无法创建目录: " + dir.getName());
    }

    private static void saveOld(File target, File backup, Journal journal) throws IOException {
        makeDirectory(backup.getParentFile());
        journal.move(target, backup);
    }

    private static void retire(File work) {
        // Rename first so a stop during cleanup cannot replay an accepted import.
        File discarded = new File(work.getParentFile(), DISCARD_PREFIX + UUID.randomUUID());
        if (work.renameTo(discarded)) deleteTree(discarded);
    }

    private static void deleteTree(File file) {
        File[] children = file.listFiles();
        if (children != null) {
            for (File child : children) deleteTree(child);
        }
        file.delete();
    }

    private static final class Journal {
        final File root;
        final File directory;
        final File committed;
        private int sequence;

        Journal(File root, File work) {
            this.root = root;
            directory = new File(work, "moves");
            committed = new File(work, "committed");
        }

        void move(File from, File to) throws IOException {
            makeDirectory(directory);
            File temporary = new File(directory, "pending");
            try (FileOutputStream stream = new FileOutputStream(temporary);
                 DataOutputStream record = new DataOutputStream(stream)) {
                record.writeUTF(from.getPath());
                record.writeUTF(to.getPath());
                record.flush();
                stream.getFD().sync();
            }
            File recorded = new File(directory, Integer.toString(sequence++));
            if (!temporary.renameTo(recorded) || !from.renameTo(to)) {
                throw new IOException("无法更新模型路径: " + to.getName());
            }
        }

        void commit() throws IOException {
            if (!committed.createNewFile()) throw new IOException("无法完成模型导入");
        }

        void rollback() throws IOException {
            if (!directory.exists()) return;
            File[] records = directory.listFiles((dir, name) -> !name.equals("pending"));
            if (records == null) throw new IOException("无法读取模型恢复记录");
            try {
                Arrays.sort(records, (a, b) -> Integer.compare(
                        Integer.parseInt(b.getName()), Integer.parseInt(a.getName())));
            } catch (NumberFormatException error) {
                throw new IOException("无效模型恢复记录", error);
            }
            for (File file : records) {
                File from;
                File to;
                try (DataInputStream record = new DataInputStream(new FileInputStream(file))) {
                    from = recordedPath(record.readUTF());
                    to = recordedPath(record.readUTF());
                }
                // An intent can survive before its rename, or after its reverse rename.
                if (from.exists() == to.exists() || (to.exists() && !to.renameTo(from))) {
                    throw new IOException("无法恢复模型路径: " + from.getName());
                }
                if (!file.delete()) throw new IOException("无法清除模型恢复记录: " + file.getName());
            }
        }

        private File recordedPath(String path) throws IOException {
            File file = new File(path);
            if (!file.getPath().startsWith(root.getPath() + File.separator)
                    || !file.getCanonicalFile().equals(file)) {
                throw new IOException("非法模型恢复路径");
            }
            return file;
        }
    }
}
