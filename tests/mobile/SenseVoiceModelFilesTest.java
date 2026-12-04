package com.stt.mobile;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;

public final class SenseVoiceModelFilesTest {
    public static void main(String[] args) throws IOException {
        Path work = Path.of(args[0]);
        Path source = Files.createDirectory(work.resolve("external"));
        Path privateFiles = Files.createDirectory(work.resolve("private"));
        Path target = privateFiles.resolve("sensevoice");

        Files.writeString(source.resolve("libmodel.so"), "OLD1");
        Files.writeString(source.resolve("tokens.txt"), "abc");
        Files.writeString(source.resolve("model.bin"), "context");
        assert Path.of(SenseVoiceModelFiles.prepare(source.toString(), privateFiles.toFile())).equals(target);
        assert Files.readString(target.resolve("libmodel.so")).equals("OLD1");
        assert Files.readString(target.resolve("model.bin")).equals("context");

        Files.writeString(source.resolve("libmodel.so"), "NEW2");
        Files.writeString(source.resolve("tokens.txt"), "def");
        Files.delete(source.resolve("model.bin"));
        Files.writeString(target.resolve(".model.bin.part"), "pending old context");
        SenseVoiceModelFiles.prepare(source.toString(), privateFiles.toFile());
        assert Files.readString(target.resolve("libmodel.so")).equals("NEW2");
        assert Files.readString(target.resolve("tokens.txt")).equals("def");
        assert !Files.exists(target.resolve("model.bin"));
        assert !Files.exists(target.resolve(".model.bin.part"));
        assert SenseVoiceModelFiles.prepare(target.toString(), privateFiles.toFile()).equals(target.toString());

        Files.writeString(source.resolve("libmodel.so"), "OLD1");
        Files.writeString(source.resolve("tokens.txt"), "abc");
        Files.writeString(source.resolve("model.bin"), "context");
        Path blocked = Files.createDirectory(target.resolve(".tokens.txt.part"));
        try {
            SenseVoiceModelFiles.prepare(source.toString(), privateFiles.toFile());
            throw new AssertionError("A staging conflict must prevent model publication");
        } catch (IOException expected) {
            assert Files.readString(target.resolve("libmodel.so")).equals("NEW2");
            assert Files.readString(target.resolve("tokens.txt")).equals("def");
            assert !Files.exists(target.resolve(".libmodel.so.part"));
        }
        Files.delete(blocked);
        SenseVoiceModelFiles.prepare(source.toString(), privateFiles.toFile());
        assert Files.readString(target.resolve("libmodel.so")).equals("OLD1");
        assert Files.readString(target.resolve("tokens.txt")).equals("abc");
        assert Files.readString(target.resolve("model.bin")).equals("context");

        Files.delete(source.resolve("model.bin"));
        Files.writeString(source.resolve("libmodel.so"), "NEW2");
        Files.delete(target.resolve("model.bin"));
        Path invalidContext = Files.createDirectory(target.resolve("model.bin"));
        Files.writeString(invalidContext.resolve("invalid"), "unexpected directory");
        try {
            SenseVoiceModelFiles.prepare(source.toString(), privateFiles.toFile());
            throw new AssertionError("An invalid context path must prevent model publication");
        } catch (IOException expected) {
            assert Files.readString(target.resolve("libmodel.so")).equals("OLD1");
        }
        System.out.println("SenseVoiceModelFiles rollback and staging tests passed");
    }
}
