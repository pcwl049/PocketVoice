package com.stt.mobile;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.Comparator;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import java.util.zip.ZipEntry;
import java.util.zip.ZipOutputStream;

public final class ModelPackImportTest {
    public static void main(String[] args) throws Exception {
        if (args.length == 2) {
            equal("sensevoice", ModelPackImport.install(
                    Path.of(args[1]).toFile(), Files.newInputStream(Path.of(args[0]))));
            return;
        }
        Path work = Files.createTempDirectory("model-pack-test");
        try {
            Path root = work.resolve("models");
            Path privateFiles = Files.createDirectory(work.resolve("private"));
            install(root, zip("sensevoice/libmodel.so", "old-lib",
                              "sensevoice/tokens.txt", "old-tokens",
                              "sensevoice/model.bin", "old-context"));
            Path senseVoice = root.resolve("sensevoice");
            Path privateModel = Path.of(SenseVoiceModelFiles.prepare(
                    senseVoice.toString(), privateFiles.toFile()));
            Files.writeString(senseVoice.resolve("note.txt"), "manual note");
            byte[] replacement = zip("./sensevoice/libmodel.so", "new-lib",
                                     "./sensevoice/tokens.txt", "new-tokens",
                                     "other/config.txt", "other pack");

            reject(root, Arrays.copyOf(replacement, replacement.length - 15));
            reject(root, zip("sensevoice/libmodel.so", "new-lib"));
            reject(root, zip("sensevoice/libmodel.so", "new-lib",
                             "sensevoice/tokens.txt", "new-tokens",
                             "./sensevoice/tokens.txt", "ambiguous tokens"));
            reject(root, zip("sensevoice/libmodel.so", "new-lib",
                             "sensevoice/tokens.txt", "new-tokens",
                             "sensevoice/model.bin", ""));
            byte[] badCrc = replacement.clone();
            int end = badCrc.length - 22;
            int central = (badCrc[end + 16] & 255) | ((badCrc[end + 17] & 255) << 8);
            badCrc[central + 16] ^= 1;
            reject(root, badCrc);
            reject(root, new ByteArrayInputStream(replacement) {
                @Override
                public void close() throws IOException {
                    throw new IOException("Synthetic document close failure");
                }
            });
            assertOriginal(root);

            Files.writeString(root.resolve("other"), "publication conflict");
            reject(root, replacement);
            assertOriginal(root);
            equal("publication conflict", Files.readString(root.resolve("other")));
            Files.delete(root.resolve("other"));
            Files.createDirectory(root.resolve("other"));
            Files.writeString(root.resolve("other/untouched.txt"), "existing file");

            equal(true, ModelPackImport.beginReading(root.toFile()));
            try {
                ModelPackImport.retainForEngine();
            } finally {
                ModelPackImport.endReading();
            }
            try {
                reject(root, replacement);
                assertOriginal(root);
            } finally {
                ModelPackImport.releaseEngine();
            }
            assertImportExcludesReader(root, replacement);
            equal("new-lib", Files.readString(senseVoice.resolve("libmodel.so")));
            equal("new-tokens", Files.readString(senseVoice.resolve("tokens.txt")));
            equal(false, Files.exists(senseVoice.resolve("model.bin")));
            equal("manual note", Files.readString(senseVoice.resolve("note.txt")));
            equal("other pack", Files.readString(root.resolve("other/config.txt")));
            equal("existing file", Files.readString(root.resolve("other/untouched.txt")));
            assertNoStaging(root);
            SenseVoiceModelFiles.prepare(senseVoice.toString(), privateFiles.toFile());
            equal("new-lib", Files.readString(privateModel.resolve("libmodel.so")));
            equal("new-tokens", Files.readString(privateModel.resolve("tokens.txt")));
            equal(false, Files.exists(privateModel.resolve("model.bin")));

            equal("sensevoice", install(root, zip("./", "",
                    "sensevoice/model.bin", "context-only", "sensevoice/tokens.txt", "context tokens")));
            equal("context-only", Files.readString(senseVoice.resolve("model.bin")));
            equal(false, Files.exists(senseVoice.resolve("libmodel.so")));
            assertNoStaging(root);
            System.out.println("ModelPackImportTest passed");
        } finally {
            try (var paths = Files.walk(work)) {
                for (Path path : paths.sorted(Comparator.reverseOrder()).toList()) Files.delete(path);
            }
        }
    }

    private static void assertImportExcludesReader(Path root, byte[] pack) throws Exception {
        CountDownLatch readyToPublish = new CountDownLatch(1);
        CountDownLatch proceed = new CountDownLatch(1);
        ByteArrayInputStream input = new ByteArrayInputStream(pack) {
            @Override
            public void close() throws IOException {
                readyToPublish.countDown();
                try {
                    if (!proceed.await(5, TimeUnit.SECONDS)) throw new IOException("Test reader did not reach the lock");
                } catch (InterruptedException error) {
                    Thread.currentThread().interrupt();
                    throw new IOException(error);
                }
            }
        };
        FutureTask<String> importResult = new FutureTask<>(() -> ModelPackImport.install(root.toFile(), input));
        new Thread(importResult, "model-import-test").start();
        try {
            equal(true, readyToPublish.await(5, TimeUnit.SECONDS));
            boolean acquired = ModelPackImport.beginReading(root.toFile());
            if (acquired) ModelPackImport.endReading();
            equal(false, acquired);
            assertOriginalModel(root);
        } finally {
            proceed.countDown();
        }
        equal("sensevoice", importResult.get(5, TimeUnit.SECONDS));
    }

    private static void assertOriginal(Path root) throws IOException {
        assertOriginalModel(root);
        assertNoStaging(root);
    }

    private static void assertOriginalModel(Path root) throws IOException {
        equal("old-lib", Files.readString(root.resolve("sensevoice/libmodel.so")));
        equal("old-tokens", Files.readString(root.resolve("sensevoice/tokens.txt")));
        equal("old-context", Files.readString(root.resolve("sensevoice/model.bin")));
        equal("manual note", Files.readString(root.resolve("sensevoice/note.txt")));
    }

    private static void assertNoStaging(Path root) throws IOException {
        try (var files = Files.list(root)) {
            equal(false, files.anyMatch(path -> path.getFileName().toString().startsWith(".model-import-")));
        }
    }

    private static String install(Path root, byte[] pack) throws IOException {
        return ModelPackImport.install(root.toFile(), new ByteArrayInputStream(pack));
    }

    private static void reject(Path root, byte[] pack) {
        reject(root, new ByteArrayInputStream(pack));
    }

    private static void reject(Path root, ByteArrayInputStream pack) {
        try {
            ModelPackImport.install(root.toFile(), pack);
            throw new AssertionError("Corrupt or conflicting model pack accepted");
        } catch (IOException expected) {
            // Existing files and staging are checked by the caller.
        }
    }

    private static byte[] zip(String... pairs) throws IOException {
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        try (ZipOutputStream zip = new ZipOutputStream(bytes)) {
            for (int i = 0; i < pairs.length; i += 2) {
                zip.putNextEntry(new ZipEntry(pairs[i]));
                zip.write(pairs[i + 1].getBytes(StandardCharsets.UTF_8));
                zip.closeEntry();
            }
        }
        return bytes.toByteArray();
    }

    private static void equal(Object expected, Object actual) {
        if (!expected.equals(actual)) throw new AssertionError("Expected " + expected + ", got " + actual);
    }
}
