// Install the release payload for the current user.
package main

import (
	"archive/zip"
	"bufio"
	"bytes"
	"crypto/sha256"
	_ "embed"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
)

//go:embed payload.zip
var payload []byte

func extract(folder string) error {
	z, err := zip.NewReader(bytes.NewReader(payload), int64(len(payload)))
	if err != nil {
		return err
	}
	for _, item := range z.File {
		if !filepath.IsLocal(item.Name) || !item.Mode().IsRegular() {
			return fmt.Errorf("invalid file %s", item.Name)
		}
		dst := filepath.Join(folder, item.Name)
		if err = os.MkdirAll(filepath.Dir(dst), 0755); err != nil {
			return err
		}
		f, err := item.Open()
		if err != nil {
			return err
		}
		data, err := io.ReadAll(f)
		f.Close()
		if err != nil {
			return err
		}
		if err = os.WriteFile(dst, data, 0644); err != nil {
			return err
		}
	}
	return nil
}

var version = "dev"

func install(check bool) error {
	base := os.Getenv("LOCALAPPDATA")
	if !filepath.IsAbs(base) {
		return fmt.Errorf("LOCALAPPDATA is missing")
	}
	base = filepath.Join(base, "Programs", "PocketDockRC")
	target := filepath.Join(base, fmt.Sprintf("%s-%.12x", version, sha256.Sum256(payload)))
	fmt.Println("PocketDock (Windows x64)")
	fmt.Println("Install location:", target)
	fmt.Println("Online setup requires at least 6 GB free space. Research files stay in LocalAppData/PocketDock/data.")
	if !check {
		fmt.Print("Install and start PocketDock? [y/N] ")
		input, _ := bufio.NewReader(os.Stdin).ReadString('\n')
		if strings.ToLower(strings.TrimSpace(input)) != "y" {
			return nil
		}
	}
	if err := os.MkdirAll(base, 0755); err != nil {
		return err
	}
	if _, err := os.Stat(target); os.IsNotExist(err) {
		stage, err := os.MkdirTemp(base, "install-")
		if err != nil {
			return err
		}
		defer os.RemoveAll(stage)
		if err = extract(stage); err != nil {
			return err
		}
		if err = os.Rename(stage, target); err != nil {
			return err
		}
	}
	cmd := exec.Command("cmd.exe", "/d", "/c", "PocketDock.cmd")
	if check {
		cmd.Args = append(cmd.Args, "--check")
	} else {
		shortcut := exec.Command("powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
			`$ErrorActionPreference='Stop'; $d=[Environment]::GetFolderPath('DesktopDirectory'); $s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'PocketDock RC.lnk')); $s.TargetPath=(Join-Path $env:PD_HOME 'PocketDock.cmd'); $s.WorkingDirectory=$env:PD_HOME; $s.Save()`)
		shortcut.Env = append(os.Environ(), "PD_HOME="+target)
		if err := shortcut.Run(); err != nil {
			fmt.Println("Desktop shortcut unavailable. Run PocketDock.cmd in", target)
		}
	}
	cmd.Dir = target
	cmd.Stdout = os.Stdout
	cmd.Stderr = os.Stderr
	cmd.Stdin = os.Stdin
	return cmd.Run()
}
func main() {
	check := len(os.Args) == 2 && os.Args[1] == "--check"
	if err := install(check); err != nil {
		fmt.Println("Installation failed:", err)
		if !check {
			fmt.Println("Press Enter to close.")
			bufio.NewReader(os.Stdin).ReadString('\n')
		}
		os.Exit(1)
	}
}
