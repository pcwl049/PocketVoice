package com.stt.mobile;

import java.io.BufferedInputStream;
import java.io.DataInputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.util.LinkedHashMap;
import java.util.Map;

final class SenseVoiceModelFiles {
    private static final int BUFFER_BYTES = 64 * 1024;
    private static final String[] REQUIRED = {"libmodel.so", "tokens.txt"};
    private static final String CONTEXT = "model.bin";

    private SenseVoiceModelFiles() {}

    static synchronized String prepare(String modelDir, File filesDir) throws IOException {
        File sourceDir = new File(modelDir);
        if (!new File(sourceDir, REQUIRED[0]).exists()) return modelDir;
        File targetDir = new File(filesDir, "sensevoice");
        if (sourceDir.getCanonicalFile().equals(targetDir.getCanonicalFile())) return modelDir;
        if (!targetDir.isDirectory() && !targetDir.mkdirs()) {
            throw new IOException("Cannot create private SenseVoice directory");
        }

        Map<File, File> staged = new LinkedHashMap<>();
        File context = new File(sourceDir, CONTEXT);
        File targetContext = new File(targetDir, CONTEXT);
        boolean hasContext = context.exists();
        if (targetContext.exists() && !targetContext.isFile()) {
            throw new IOException("Invalid private SenseVoice context path");
        }
        try {
            for (String name : REQUIRED) stage(sourceDir, targetDir, name, staged);
            if (hasContext) stage(sourceDir, targetDir, CONTEXT, staged);
            else clearPart(targetDir, CONTEXT);
            if (context.exists() != hasContext) throw new IOException("SenseVoice context changed while reading");
            for (Map.Entry<File, File> item : staged.entrySet()) {
                if (!item.getKey().renameTo(item.getValue())) {
                    throw new IOException("Cannot publish " + item.getValue().getName());
                }
            }
            if (!hasContext && targetContext.exists() && !targetContext.delete()) {
                throw new IOException("Cannot remove stale SenseVoice context");
            }
        } finally {
            for (File part : staged.keySet()) part.delete();
        }
        return targetDir.getAbsolutePath();
    }

    private static void stage(File sourceDir, File targetDir, String name, Map<File, File> staged)
            throws IOException {
        File source = new File(sourceDir, name);
        File target = new File(targetDir, name);
        if (!source.isFile() || source.length() == 0 || (target.exists() && !target.isFile())) {
            throw new IOException("Invalid SenseVoice model file " + name);
        }
        File part = clearPart(targetDir, name);
        if (target.isFile() && sameBytes(source, target)) return;
        staged.put(part, target);
        try (FileInputStream input = new FileInputStream(source);
             FileOutputStream output = new FileOutputStream(part)) {
            byte[] bytes = new byte[BUFFER_BYTES];
            int count;
            while ((count = input.read(bytes)) != -1) output.write(bytes, 0, count);
            output.getFD().sync();
        }
        if (!sameBytes(source, part)) throw new IOException("SenseVoice source changed while reading " + name);
    }

    private static File clearPart(File targetDir, String name) throws IOException {
        File part = new File(targetDir, "." + name + ".part");
        if (part.exists() && (!part.isFile() || !part.delete())) {
            throw new IOException("Cannot replace temporary model file " + name);
        }
        return part;
    }

    static boolean sameBytes(File a, File b) throws IOException {
        long remaining = a.length();
        if (remaining != b.length()) return false;
        byte[] left = new byte[BUFFER_BYTES];
        byte[] right = new byte[BUFFER_BYTES];
        try (DataInputStream inputA = new DataInputStream(new BufferedInputStream(new FileInputStream(a)));
             DataInputStream inputB = new DataInputStream(new BufferedInputStream(new FileInputStream(b)))) {
            while (remaining > 0) {
                int count = (int) Math.min(remaining, left.length);
                inputA.readFully(left, 0, count);
                inputB.readFully(right, 0, count);
                for (int i = 0; i < count; ++i) {
                    if (left[i] != right[i]) return false;
                }
                remaining -= count;
            }
            return inputA.read() == -1 && inputB.read() == -1;
        }
    }
}
