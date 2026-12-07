# Called from Rust through JNI by name.
-keep class app.livetrans.Native { *; }
-keep interface app.livetrans.Native$Listener { *; }
-keep class * implements app.livetrans.Native$Listener { *; }
